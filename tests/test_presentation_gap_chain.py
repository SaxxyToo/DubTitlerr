"""#283: the presentation re-pass closes every gap under 12 frames to two frames."""

import pytest

from dubtitlerr.pipeline import presentation, reflow


def _pair(next_speech_start=12.22):
    return [
        {"text": "We should go now.", "speech_start": 10.0, "speech_end": 11.5},
        {"text": "Right behind you.", "speech_start": next_speech_start, "speech_end": next_speech_start + 1.2},
    ]


def test_a_short_gap_is_closed_to_two_frames():
    cards, stats = presentation._time_cards(_pair(), None)
    assert cards[1]["start"] - cards[0]["end"] == pytest.approx(reflow.MIN_GAP)
    assert stats["gaps_chained"] == 1


def test_a_gap_of_half_a_second_or_more_is_left():
    cards, stats = presentation._time_cards(_pair(next_speech_start=12.72), None)
    assert cards[1]["start"] - cards[0]["end"] == pytest.approx(0.8 - presentation.EARLY)
    assert stats["gaps_chained"] == 0


def test_a_card_with_half_a_second_of_air_is_still_chained():
    cards = [
        {"text": "Hey.", "speech_start": 10.0, "speech_end": 10.3},  # floor holds it to 10.88
        {"text": "Over here.", "speech_start": 11.2, "speech_end": 12.0},
    ]
    out, stats = presentation._time_cards(cards, None)
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)
    assert stats["gaps_chained"] == 1


def test_a_chained_card_never_passes_the_display_ceiling():
    cards = [
        {"text": "A long line that runs on.", "speech_start": 10.0, "speech_end": 10.0 + presentation.MAX_DISPLAY - 0.1},
        {"text": "Next.", "speech_start": 10.0 + presentation.MAX_DISPLAY + 0.2, "speech_end": 18.5},
    ]
    out, _ = presentation._time_cards(cards, None)
    assert out[0]["end"] - out[0]["start"] <= presentation.MAX_DISPLAY + 1e-9
    assert out[0]["end"] <= out[1]["start"]


def test_restructure_chains_and_keeps_every_word():
    words = [
        {"start": 10.0, "end": 10.4, "text": "We"},
        {"start": 10.4, "end": 10.8, "text": "should"},
        {"start": 10.8, "end": 11.1, "text": "go"},
        {"start": 11.1, "end": 11.5, "text": "now."},
        {"start": 12.22, "end": 12.6, "text": "Right"},
        {"start": 12.6, "end": 13.0, "text": "behind"},
        {"start": 13.0, "end": 13.42, "text": "you."},
    ]
    cards = [
        {"start": 10.0, "end": 11.5, "text": "We should go now."},
        {"start": 12.22, "end": 13.42, "text": "Right behind you."},
    ]
    out, report = presentation.restructure(cards, words, None)
    assert report["words_preserved"] and report["gaps_chained"] == 1
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)
