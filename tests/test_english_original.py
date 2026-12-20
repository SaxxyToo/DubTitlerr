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


# --- classify_original: the shared gate rule, fail closed (#307) ----------------------


def test_classify_original_keeps_the_ordinary_answers(monkeypatch):
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: [track("eng"), track("en")])
    assert media_select.classify_original("ep.mkv") == (media_select.ORIGINAL_ENGLISH, "")
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: [track("jpn"), track("eng")])
    assert media_select.classify_original("ep.mkv") == (media_select.ORIGINAL_DUBBED, "")


def test_classify_original_fails_closed_when_the_probe_cannot_answer(monkeypatch):
    """#307: an ffprobe error or an unknown (empty) result is its own answer -- never
    "dubbed", which would let an English original through to repair and publish."""

    def boom(v, timeout):
        raise media_select.MediaProbeError("unreadable")

    monkeypatch.setattr(media_select, "probe_audio_streams", boom)
    state, reason = media_select.classify_original("ep.mkv")
    assert state == media_select.ORIGINAL_PROBE_FAILED
    assert "unreadable" in reason

    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: [])
    assert media_select.classify_original("ep.mkv")[0] == media_select.ORIGINAL_PROBE_FAILED
