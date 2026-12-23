"""A card too fast to read takes the free time after it. Every card starts a little sooner where the time is free."""

import pytest

from dubtitlerr.pipeline import presentation, reflow

FAST = "I told you we should never have come back here."  # 47 characters


def _card(text, s, e):
    return {"text": text, "speech_start": s, "speech_end": e}


def _cps(c):
    return len(c["text"]) / (c["end"] - c["start"])


def test_a_fast_card_is_held_until_it_can_be_read():
    out, stats = presentation._time_cards([_card(FAST, 10.0, 11.8), _card("Now go.", 15.0, 16.2)], None)
    assert _cps(out[0]) <= presentation.READ_CPS
    assert out[0]["end"] > 11.8 + presentation.LINGER  # longer than the ordinary hold
    assert out[0]["start"] == pytest.approx(10.0 - presentation.LEAD_IN - presentation.EARLY)
    assert out[1]["start"] == pytest.approx(15.0 - presentation.LEAD_IN - presentation.EARLY)
    assert stats["fast_held"] == 1


def test_the_hold_stops_at_its_limit():
    out, stats = presentation._time_cards([_card(FAST, 10.0, 11.0), _card("Now go.", 15.0, 16.2)], None)
    assert out[0]["end"] == pytest.approx(11.0 + presentation.READ_HOLD)
    assert _cps(out[0]) > presentation.READ_CPS  # helped, still fast: the words came that fast
    assert stats["fast_held"] == 1


def test_a_card_starts_sooner_into_free_time():
    out, stats = presentation._time_cards([_card("Wait.", 5.0, 6.0), _card("We should go now.", 10.0, 11.5)], None)
    assert out[1]["start"] == pytest.approx(10.0 - presentation.LEAD_IN - presentation.EARLY)
    assert stats["led_early"] == 2


def test_a_sooner_start_stops_at_the_card_before_and_does_not_shorten_it():
    alone, _ = presentation._time_cards([_card("We should go now.", 8.0, 9.44)], None)
    out, _ = presentation._time_cards([_card("We should go now.", 8.0, 9.44), _card(FAST, 10.0, 11.0)], None)
    assert out[0]["end"] == pytest.approx(alone[0]["end"])
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)


def test_a_sooner_start_never_passes_the_display_ceiling():
    out, _ = presentation._time_cards([_card("A long line that runs on.", 10.0, 10.0 + presentation.MAX_DISPLAY + 1)], None)
    assert out[0]["end"] - out[0]["start"] == pytest.approx(presentation.MAX_DISPLAY)


def test_a_sooner_start_never_goes_below_zero():
    out, _ = presentation._time_cards([_card(FAST, 0.15, 1.0)], None)
    assert out[0]["start"] == pytest.approx(0.0)


def test_the_hold_stops_before_the_next_card_and_does_not_move_it():
    out, _ = presentation._time_cards([_card(FAST, 10.0, 11.0), _card("Now go.", 11.75, 13.0)], None)
    assert out[1]["start"] == pytest.approx(11.75 - presentation.LEAD_IN)
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)


def test_a_fast_card_with_speech_right_behind_it_is_left_alone():
    out, stats = presentation._time_cards([_card(FAST, 10.0, 11.5), _card("Now go.", 11.6, 13.0)], None)
    assert out[1]["start"] == pytest.approx(11.6 - presentation.LEAD_IN)
    assert out[0]["end"] == pytest.approx(out[1]["start"] - reflow.MIN_GAP)
    assert stats["fast_held"] == 0


def test_a_readable_card_keeps_the_ordinary_hold():
    out, stats = presentation._time_cards([_card("We should go now.", 10.0, 11.5), _card("Now go.", 15.0, 16.2)], None)
    assert out[0]["end"] == pytest.approx(11.5 + presentation.LINGER)
    assert stats["fast_held"] == 0


def test_the_last_card_is_not_held_past_the_end_of_the_video():
    out, _ = presentation._time_cards([_card(FAST, 10.0, 11.0)], 11.5)
    assert out[0]["end"] == pytest.approx(11.5)


def test_a_short_gap_left_by_the_hold_is_closed():
    # held to about 12.24, 0.3 s before the next card: closed to MIN_GAP like any other short gap
    out, stats = presentation._time_cards([_card(FAST, 10.0, 11.8), _card("Now go.", 12.66, 14.0)], None)
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)
    assert stats["gaps_chained"] == 1
