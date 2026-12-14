"""English-original shows have no dub, so they must never get dubtitles."""

from dubtitlerr.core import media_select


def track(lang):
    return {"codec_type": "audio", "tags": {"language": lang}}


def test_all_english_audio_is_english_original():
    assert media_select.english_original([track("eng"), track("eng")]) is True


def test_an_english_and_japanese_pair_is_a_dub_show():
    assert media_select.english_original([track("jpn"), track("eng")]) is False


def test_unknown_is_not_english():
    assert media_select.english_original([track("und")]) is False
    assert media_select.english_original([track("eng"), track("und")]) is False
    assert media_select.english_original([{"codec_type": "audio"}]) is False


def test_no_audio_is_not_a_verdict():
    assert media_select.english_original([]) is False
    assert media_select.english_original([{"codec_type": "video"}]) is False
