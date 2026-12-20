"""#290: the presentation re-pass times cards from the cleaned word timeline, as reflow does."""

import pytest

from dubtitlerr.core import artifact_store, common
from dubtitlerr.pipeline import presentation, word_span


def test_an_onset_inside_measured_silence_moves_to_the_silence_end():
    words = [{"text": "Wait", "start": 10.0, "end": 12.4, "prob": 0.9}]
    out = presentation.clean_word_times(words, [{"start": 9.5, "end": 12.0}])
    assert out[0]["start"] == pytest.approx(12.0)
    assert words[0]["start"] == 10.0  # input untouched


def test_a_ghost_span_is_clamped_as_in_generate():
    words = [{"text": "it's", "start": 1.6, "end": 12.0, "prob": 0.07}]
    out = presentation.clean_word_times(words, None)
    assert out[0]["start"] == pytest.approx(12.0 - word_span.CLAMP_SPAN)


def test_without_measurement_only_the_span_guard_applies():
    words = [{"text": "Hi", "start": 5.0, "end": 5.3, "prob": 0.9}]
    assert presentation.clean_word_times(words, None) == words


def test_load_words_returns_the_cleaned_timeline(monkeypatch):
    doc = {"words": [{"text": "Wait", "start": 10.0, "end": 12.4, "prob": 0.9}], "segments": []}
    monkeypatch.setattr(common, "read_words", lambda stem: doc)
    monkeypatch.setattr(artifact_store, "get_json", lambda stem, kind: {"regions": [{"start": 9.5, "end": 12.0}]})
    out = presentation._load_words("x")
    assert out["words"][0]["start"] == pytest.approx(12.0)
    assert doc["words"][0]["start"] == 10.0


def test_unreadable_silence_still_loads_the_words(monkeypatch):
    doc = {"words": [{"text": "Hi", "start": 5.0, "end": 5.3, "prob": 0.9}]}
    monkeypatch.setattr(common, "read_words", lambda stem: doc)

    def boom(stem, kind):
        raise OSError

    monkeypatch.setattr(artifact_store, "get_json", boom)
    assert presentation._load_words("x")["words"] == doc["words"]
