"""#283: the presentation re-pass closes short gaps the way reflow does, instead of undoing it."""

import pytest

from dubtitlerr.pipeline import presentation, reflow

FAR_AWAY = [{"start": 50.0, "end": 51.0}]  # measured, but nowhere near these cards


def _pair(next_speech_start=12.22):
    return [
        {"text": "We should go now.", "speech_start": 10.0, "speech_end": 11.5},
        {"text": "Right behind you.", "speech_start": next_speech_start, "speech_end": next_speech_start + 1.2},
    ]


def test_a_short_gap_that_is_not_a_pause_is_closed_to_two_frames():
    cards, stats = presentation._time_cards(_pair(), None, FAR_AWAY)
    assert cards[1]["start"] - cards[0]["end"] == pytest.approx(reflow.MIN_GAP)
    assert stats["gaps_chained"] == 1


def test_a_measured_pause_stays_open():
    pause = [{"start": 11.6, "end": 12.1}]
    cards, stats = presentation._time_cards(_pair(), None, pause)
    assert cards[1]["start"] - cards[0]["end"] == pytest.approx(0.3)
    assert stats["gaps_chained"] == 0


def test_without_measurement_nothing_is_chained():
    cards, stats = presentation._time_cards(_pair(), None, None)
    assert cards[1]["start"] - cards[0]["end"] == pytest.approx(0.3)
    assert stats["gaps_chained"] == 0


def test_a_gap_of_half_a_second_or_more_is_left():
    cards, _ = presentation._time_cards(_pair(next_speech_start=12.72), None, FAR_AWAY)
    assert cards[1]["start"] - cards[0]["end"] == pytest.approx(0.8)


def test_a_card_that_already_has_half_a_second_of_air_keeps_its_end():
    cards = [
        {"text": "Hey.", "speech_start": 10.0, "speech_end": 10.3},  # floor holds it to 10.88: 0.58 s of air
        {"text": "Over here.", "speech_start": 11.2, "speech_end": 12.0},
    ]
    out, stats = presentation._time_cards(cards, None, FAR_AWAY)
    assert out[0]["end"] == pytest.approx(10.0 - presentation.LEAD_IN + presentation.MIN_DISPLAY)
    assert stats["gaps_chained"] == 0


def test_restructure_passes_the_silences_through_and_keeps_every_word():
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
    out, report = presentation.restructure(cards, words, None, FAR_AWAY)
    assert report["words_preserved"] and report["gaps_chained"] == 1
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)
    plain, plain_report = presentation.restructure(cards, words, None)
    assert plain_report["gaps_chained"] == 0 and plain[1]["start"] - plain[0]["end"] > 0.2
