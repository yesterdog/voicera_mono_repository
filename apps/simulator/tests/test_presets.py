import pytest

from apps.simulator import presets


def test_ships_barge_in_and_backchannel():
    ids = [p.id for p in presets.list_presets()]
    assert "barge_in" in ids and "backchannel" in ids


@pytest.mark.parametrize("preset_id", ["barge_in", "backchannel"])
@pytest.mark.parametrize("language", ["hi", "mr"])
def test_hindi_and_marathi_lines_are_in_devanagari(preset_id, language):
    preset, text = presets.resolve(preset_id, language)
    assert preset.id == preset_id and text.strip()
    assert any("ऀ" <= ch <= "ॿ" for ch in text)  # Devanagari


def test_kinds_drive_the_verdict_type():
    assert presets.get_preset("barge_in").kind == "barge_in"
    assert presets.get_preset("backchannel").kind == "backchannel"


def test_backchannel_is_shorter_than_a_real_interruption():
    short = presets.resolve("backchannel", "hi")[1]
    long = presets.resolve("barge_in", "hi")[1]
    assert len(short.split()) < len(long.split())


def test_unknown_preset_and_language_rejected():
    with pytest.raises(presets.UnknownPreset):
        presets.get_preset("nope")
    with pytest.raises(presets.UnknownLanguage):
        presets.resolve("barge_in", "xx")


def test_listing_is_json_ready():
    import json
    rows = [p.to_dict() for p in presets.list_presets()]
    json.dumps(rows, ensure_ascii=False)
    assert {"id", "label", "description", "kind", "languages", "trigger_after_ms"} <= set(rows[0])
    assert rows[0]["languages"][:2] == ["hi", "mr"] and "en" in rows[0]["languages"]
    assert "utterances" not in rows[0] or isinstance(rows[0]["utterances"], dict)
