"""The languages the simulated caller can speak, and how a mixed-language line is split."""
import pytest

from apps.simulator import languages as L
from apps.simulator import presets

EXPECTED = ["hi", "mr", "en", "bn", "ta", "te", "gu", "kn", "ml", "pa"]


def test_the_catalogue_lists_every_language_the_caller_can_speak():
    assert L.codes() == EXPECTED
    for code in EXPECTED:
        lang = L.get(code)
        assert lang.name and lang.sarvam_code.endswith("-IN") and lang.script


def test_unknown_languages_are_rejected():
    with pytest.raises(L.UnknownLanguage):
        L.get("xx")


@pytest.mark.parametrize("preset_id", ["barge_in", "backchannel", "steered"])
@pytest.mark.parametrize("code", EXPECTED)
def test_every_scenario_has_a_line_in_every_language(preset_id, code):
    preset, text = presets.resolve(preset_id, code)
    assert text.strip()
    scripts = {L.script_of(ch) for ch in text if L.script_of(ch)}
    assert scripts == {L.get(code).script}, f"{code} line is not written in its own script"


@pytest.mark.parametrize("code", EXPECTED)
def test_every_language_has_a_priming_line_in_its_own_script(code):
    line = presets.priming_line(code)
    assert len(line) > 5
    assert {L.script_of(ch) for ch in line if L.script_of(ch)} == {L.get(code).script}


def test_the_scenarios_list_all_the_languages():
    for preset in presets.list_presets():
        assert preset.to_dict()["languages"] == EXPECTED


@pytest.mark.parametrize("ch,script", [
    ("a", "Latin"), ("Z", "Latin"), ("अ", "Devanagari"), ("ক", "Bengali"), ("த", "Tamil"), ("త", "Telugu"),
    ("ગ", "Gujarati"), ("ಕ", "Kannada"), ("മ", "Malayalam"), ("ਪ", "Gurmukhi"),
    ("1", None), (" ", None), ("।", None), (".", None), ("₹", None),
])
def test_script_of(ch, script):
    assert L.script_of(ch) == script


def runs(text, base):
    return [(s.language, s.text) for s in L.segment_by_language(text, base)]


def test_a_line_in_one_language_is_one_segment():
    assert runs("मुझे अपनी किस्त बताइए", "hi") == [("hi", "मुझे अपनी किस्त बताइए")]
    assert runs("what is my balance", "hi") == [("en", "what is my balance")]


def test_hindi_with_english_interspersed_is_split_by_language():
    assert runs("मुझे अपनी EMI की due date बताइए", "hi") == [
        ("hi", "मुझे अपनी"), ("en", "EMI"), ("hi", "की"), ("en", "due date"), ("hi", "बताइए")]


def test_the_base_language_decides_which_language_a_shared_script_is():
    assert runs("मला EMI बद्दल सांगा", "mr") == [("mr", "मला"), ("en", "EMI"), ("mr", "बद्दल सांगा")]
    assert runs("मला EMI बद्दल सांगा", "hi")[0][0] == "hi"
    assert runs("मुझे EMI बताइए", "en") == [("hi", "मुझे"), ("en", "EMI"), ("hi", "बताइए")]   # no Devanagari language: Hindi


def test_other_scripts_are_spoken_in_their_own_language():
    assert runs("எனக்கு EMI தேதி சொல்லுங்கள்", "ta") == [("ta", "எனக்கு"), ("en", "EMI"), ("ta", "தேதி சொல்லுங்கள்")]
    assert runs("ਮੈਨੂੰ due date ਦੱਸੋ", "hi") == [("pa", "ਮੈਨੂੰ"), ("en", "due date"), ("pa", "ਦੱਸੋ")]


def test_digits_and_punctuation_stay_with_the_words_they_sit_next_to():
    assert runs("मेरा 500 रुपये EMI है।", "hi") == [("hi", "मेरा 500 रुपये"), ("en", "EMI"), ("hi", "है।")]
    assert runs("EMI, due date.", "hi") == [("en", "EMI, due date.")]


def test_text_with_no_letters_uses_the_base_language():
    assert runs("123", "hi") == [("hi", "123")]
    assert runs("  ", "hi") == []
    assert runs("", "hi") == []


def test_characters_of_unknown_scripts_stay_in_the_language_they_appear_in():
    assert runs("मुझे 你好 बताइए", "hi") == [("hi", "मुझे 你好 बताइए")]


def test_segmenting_never_loses_or_reorders_text():
    text = "मुझे अपनी EMI की due date बताइए, please. धन्यवाद!"
    joined = " ".join(s.text for s in L.segment_by_language(text, "hi"))
    assert joined.replace(" ", "") == text.replace(" ", "")


def test_an_unknown_base_language_is_rejected():
    with pytest.raises(L.UnknownLanguage):
        L.segment_by_language("hello", "xx")


@pytest.mark.parametrize("code", EXPECTED)
def test_every_language_has_a_continue_line_that_is_a_sentence_in_its_own_script(code):
    line = presets.continue_line(code)
    assert len(line.split()) >= 3, "a reply of one word is not treated as a turn by the agent"
    assert {L.script_of(ch) for ch in line if L.script_of(ch)} == {L.get(code).script}


@pytest.mark.parametrize("code", EXPECTED)
def test_every_language_has_a_follow_up_line_that_is_a_sentence_in_its_own_script(code):
    line = presets.followup_line(code)
    assert len(line.split()) >= 3, "a reply of one word is not treated as a turn by the agent"
    assert {L.script_of(ch) for ch in line if L.script_of(ch)} == {L.get(code).script}
    assert line not in (presets.priming_line(code), presets.continue_line(code))


def test_a_follow_up_line_for_an_unknown_language_is_refused():
    with pytest.raises(L.UnknownLanguage):
        presets.followup_line("xx")
