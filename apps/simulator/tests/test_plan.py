"""The call plan: strict validation, defaults, and the old scenarios as plans."""
import pytest

from apps.simulator import plan as P
from apps.simulator.channel import MAX_CALL_S, MIN_CALL_S


def parse(**kw):
    return P.parse_plan({"call": {"language": "hi"}, **kw})


def test_an_empty_plan_is_a_smooth_call_with_defaults():
    plan = P.parse_plan({"call": {"language": "hi"}})
    assert plan.language == "hi" and plan.length_s == 300
    assert plan.enabled_tests() == []
    assert plan.respond is True        # the caller replies to the agent unless told not to
    assert plan.to_dict() == {"version": 1, "call": {"language": "hi", "length_s": 300, "respond": True},
                              "behaviours": {}}


def test_a_bare_tick_uses_the_defaults():
    plan = parse(behaviours={"barge_in": {"on": True}, "backchannel": {"on": True}})
    assert plan.barge_in.after_ms == 2500 and plan.barge_in.text is None
    assert plan.enabled_tests() == ["backchannel", "barge_in"]      # execution order
    assert plan.to_dict()["behaviours"] == {
        "backchannel": {"on": True},
        "barge_in": {"on": True, "after_ms": 2500, "text": None},
    }


def test_a_behaviour_that_is_off_is_not_run_and_not_stored():
    plan = parse(behaviours={"barge_in": {"on": False}})
    assert plan.enabled_tests() == [] and plan.to_dict()["behaviours"] == {}


def test_settings_are_taken_from_the_plan():
    plan = P.parse_plan({"call": {"language": "mr", "length_s": 600},
                         "behaviours": {"barge_in": {"on": True, "after_ms": 4000, "text": "थांबा"}}})
    assert (plan.language, plan.length_s, plan.barge_in.after_ms, plan.barge_in.text) == ("mr", 600, 4000, "थांबा")


def test_plan_round_trips_through_its_dict_form():
    plan = parse(behaviours={"barge_in": {"on": True, "after_ms": 3000}, "backchannel": {"on": True}})
    assert P.parse_plan(plan.to_dict()).to_dict() == plan.to_dict()


@pytest.mark.parametrize("data,fragment", [
    ({}, "call"),
    ({"call": {}}, "language"),
    ({"call": {"language": "xx"}}, "language"),
    ({"call": {"language": "hi", "length_s": MIN_CALL_S - 1}}, "length"),
    ({"call": {"language": "hi", "length_s": MAX_CALL_S + 1}}, "length"),
    ({"call": {"language": "hi", "length_s": "300"}}, "length"),
    ({"call": {"language": "hi", "length_s": True}}, "length"),
    ({"call": {"language": "hi", "respond": "yes"}}, "respond"),
    ({"call": {"language": "hi"}, "behaviours": {"barge_in": {"on": True, "after_ms": 100}}}, "after_ms"),
    ({"call": {"language": "hi"}, "behaviours": {"barge_in": {"on": True, "after_ms": 600000}}}, "after_ms"),
    ({"call": {"language": "hi"}, "behaviours": {"barge_in": {"on": True, "after_ms": 2.5}}}, "after_ms"),
    ({"call": {"language": "hi"}, "behaviours": {"barge_in": {"on": True, "text": "  "}}}, "text"),
    ({"call": {"language": "hi"}, "behaviours": {"barge_in": {"on": True, "text": "x" * 301}}}, "text"),
    ({"call": {"language": "hi"}, "behaviours": {"barge_in": {"on": "yes"}}}, "on"),
    ({"call": {"language": "hi"}, "behaviours": {"barge_in": True}}, "barge_in"),
    ({"call": {"language": "hi"}, "behaviours": []}, "behaviours"),
    ({"version": 2, "call": {"language": "hi"}}, "version"),
    ([], "plan"),
])
def test_invalid_plans_say_what_is_wrong(data, fragment):
    with pytest.raises(P.PlanError) as exc:
        P.parse_plan(data)
    assert any(fragment in problem for problem in exc.value.problems), exc.value.problems


def test_unknown_keys_are_refused_so_a_setting_never_silently_does_nothing():
    with pytest.raises(P.PlanError) as exc:
        P.parse_plan({"call": {"language": "hi"}, "behaviours": {"noise": {"on": True}}, "extra": 1})
    text = " ".join(exc.value.problems)
    assert "noise" in text and "extra" in text
    with pytest.raises(P.PlanError) as exc:
        parse(behaviours={"barge_in": {"on": True, "volume": 3}})
    assert "volume" in " ".join(exc.value.problems)


def test_every_problem_is_reported_at_once():
    with pytest.raises(P.PlanError) as exc:
        P.parse_plan({"call": {"language": "xx", "length_s": 5},
                      "behaviours": {"barge_in": {"on": True, "after_ms": 1}}})
    assert len(exc.value.problems) == 3


# ---- the old scenarios are plans ------------------------------------------------------------

def test_the_old_scenarios_map_to_plans():
    barge = P.plan_for_preset("barge_in", "hi")
    assert barge.enabled_tests() == ["barge_in"] and barge.language == "hi"
    back = P.plan_for_preset("backchannel", "mr")
    assert back.enabled_tests() == ["backchannel"] and back.language == "mr"
    steered = P.plan_for_preset("steered", "en", max_duration_s=120)
    assert steered.enabled_tests() == [] and steered.length_s == 120


def test_an_unknown_preset_or_language_is_refused():
    with pytest.raises(ValueError):
        P.plan_for_preset("nope", "hi")
    with pytest.raises(ValueError):
        P.plan_for_preset("barge_in", "xx")


# ---- the catalogue the create page is drawn from -------------------------------------------

def test_the_catalogue_describes_every_test_and_its_settings():
    catalogue = P.catalogue()
    ids = [t["id"] for t in catalogue["tests"]]
    assert ids == ["barge_in", "follow_up", "backchannel"]
    assert [t["live"] for t in catalogue["tests"]] == [True, True, False]   # backchannel only runs from a plan
    barge = catalogue["tests"][0]
    assert barge["label"] and barge["description"]
    fields = {f["key"]: f for f in barge["settings"]}
    assert fields["after_ms"]["type"] == "milliseconds" and fields["after_ms"]["default"] == 2500
    assert fields["after_ms"]["min"] == 500 and fields["after_ms"]["max"] == 60000
    assert fields["text"]["type"] == "text" and fields["text"]["optional"] is True
    assert catalogue["call"]["length_s"] == {"default": 300, "min": MIN_CALL_S, "max": MAX_CALL_S,
                                             "options": [60, 120, 300, 600, 900, 1800]}
    assert catalogue["call"]["languages"][:2] == ["hi", "mr"]


def test_catalogue_defaults_are_what_the_parser_uses():
    catalogue = P.catalogue()
    for test in catalogue["tests"]:
        defaults = {f["key"]: f["default"] for f in test["settings"]}
        plan = P.parse_plan({"call": {"language": "hi"}, "behaviours": {test["id"]: {"on": True}}})
        stored = plan.to_dict()["behaviours"][test["id"]]
        assert {k: stored[k] for k in defaults} == defaults


def test_the_caller_replies_to_the_agent_unless_the_plan_says_otherwise():
    assert P.parse_plan({"call": {"language": "hi"}}).respond is True
    assert P.parse_plan({"call": {"language": "hi", "respond": False}}).respond is False
    assert P.parse_plan({"call": {"language": "hi", "respond": False}}).to_dict()["call"]["respond"] is False


def test_the_old_scripted_scenarios_keep_a_silent_caller_but_a_plain_call_replies():
    assert P.plan_for_preset("barge_in", "hi").respond is False
    assert P.plan_for_preset("backchannel", "hi").respond is False
    assert P.plan_for_preset("steered", "hi").respond is True
    assert P.plan_for_preset("call", "hi").respond is True


def test_the_catalogue_says_the_caller_replies_by_default():
    assert P.catalogue()["call"]["respond"] == {"default": True}


# ---- follow-up questions -------------------------------------------------------------------

def test_a_bare_follow_up_tick_asks_one_generic_question():
    plan = parse(behaviours={"follow_up": {"on": True}})
    assert plan.follow_up.questions == ()
    assert plan.enabled_tests() == ["follow_up"]
    assert plan.timed_tests() == []          # it is asked in the conversation, not at a moment of the agent's speech
    assert plan.to_dict()["behaviours"] == {"follow_up": {"on": True, "questions": []}}


def test_follow_up_questions_are_taken_from_the_plan_and_trimmed():
    plan = parse(behaviours={"follow_up": {"on": True, "questions": ["  फ़ीस कितनी है?  ", "कब तक?"]}})
    assert plan.follow_up.questions == ("फ़ीस कितनी है?", "कब तक?")
    assert P.parse_plan(plan.to_dict()).to_dict() == plan.to_dict()


def test_follow_ups_run_after_the_timed_tests_in_the_list_of_tests():
    plan = parse(behaviours={"follow_up": {"on": True}, "barge_in": {"on": True}, "backchannel": {"on": True}})
    assert plan.enabled_tests() == ["backchannel", "barge_in", "follow_up"]
    assert plan.timed_tests() == ["backchannel", "barge_in"]


def test_a_follow_up_that_is_off_is_not_stored():
    assert parse(behaviours={"follow_up": {"on": False}}).follow_up is None


@pytest.mark.parametrize("block,fragment", [
    ({"on": True, "questions": "फ़ीस?"}, "questions"),
    ({"on": True, "questions": [1]}, "questions"),
    ({"on": True, "questions": ["  "]}, "questions"),
    ({"on": True, "questions": ["x" * 301]}, "questions"),
    ({"on": True, "questions": ["a?"] * (P.MAX_FOLLOW_UPS + 1)}, "questions"),
    ({"on": True, "depth": 2}, "depth"),
    ({"on": "yes"}, "on"),
])
def test_invalid_follow_up_settings_say_what_is_wrong(block, fragment):
    with pytest.raises(P.PlanError) as exc:
        parse(behaviours={"follow_up": block})
    assert any(fragment in problem for problem in exc.value.problems), exc.value.problems


def test_a_follow_up_needs_a_caller_that_replies():
    """Without replies there is no answer to follow up on."""
    with pytest.raises(P.PlanError) as exc:
        P.parse_plan({"call": {"language": "hi", "respond": False}, "behaviours": {"follow_up": {"on": True}}})
    assert any("follow_up" in problem and "repl" in problem for problem in exc.value.problems)
    P.parse_plan({"call": {"language": "hi", "respond": False}, "behaviours": {"follow_up": {"on": False}}})


def test_the_catalogue_describes_the_follow_up_settings():
    follow = next(t for t in P.catalogue()["tests"] if t["id"] == "follow_up")
    assert follow["label"] and follow["description"] and follow["live"] is True
    questions = {f["key"]: f for f in follow["settings"]}["questions"]
    assert questions["type"] == "lines" and questions["default"] == [] and questions["optional"] is True
    assert questions["max_items"] == P.MAX_FOLLOW_UPS and questions["max_length"] == 300
