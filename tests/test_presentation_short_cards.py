"""#283: a card too short to read takes time from what follows, by at most MAX_START_DELAY."""

import pytest

from dubtitlerr.pipeline import presentation, reflow


def _card(text, s, e):
    return {"text": text, "speech_start": s, "speech_end": e}


def test_a_short_card_pushes_the_next_start_later_and_reaches_the_minimum():
    cards = [_card("Go.", 10.0, 10.2), _card("Now, before they see us.", 10.6, 12.4)]
    out, stats = presentation._time_cards(cards, None)
    assert out[0]["end"] - out[0]["start"] >= presentation.MIN_CARD - 1e-9
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)
    assert out[1]["start"] > 10.6 - presentation.LEAD_IN  # later than its own lead-in, never earlier
    assert stats["short_lengthened"] == 1 and stats["starts_delayed"] == 1


def test_no_start_moves_more_than_the_limit():
    # the follower starts almost at once: reaching the minimum would delay it past the limit
    cards = [_card("Go.", 10.0, 10.1), _card("Now.", 10.15, 10.4)]
    out, stats = presentation._time_cards(cards, None)
    assert out[1]["start"] == pytest.approx(10.15 - presentation.LEAD_IN)
    assert out[0]["end"] - out[0]["start"] < presentation.MIN_CARD
    assert stats["short_unfixable"] == 1 and stats["starts_delayed"] == 0


def test_a_shift_past_the_media_end_is_not_made():
    cards = [_card("Go.", 10.0, 10.2), _card("Now.", 10.6, 10.9)]
    out, stats = presentation._time_cards(cards, 10.75)
    assert out[1]["start"] == pytest.approx(10.6 - presentation.LEAD_IN)
    assert stats["short_unfixable"] == 1


def test_a_card_that_already_meets_the_minimum_moves_nothing():
    cards = [_card("We should go now.", 10.0, 11.5), _card("Right behind you.", 12.0, 13.2)]
    out, stats = presentation._time_cards(cards, None)
    assert [c["start"] for c in out] == pytest.approx(
        [10.0 - presentation.LEAD_IN - presentation.EARLY, 12.0 - presentation.LEAD_IN]
    )
    assert stats["short_lengthened"] == 0 and stats["starts_delayed"] == 0


def test_making_room_only_moves_starts_later():
    cards = [_card("Go.", 10.0, 10.2), _card("Now.", 10.5, 10.8), _card("Run, all of you, now.", 11.3, 13.0)]
    before = [c["speech_start"] - presentation.LEAD_IN - presentation.EARLY for c in cards]
    out, _ = presentation._time_cards(cards, None)
    assert all(c["start"] >= b - 1e-9 for c, b in zip(out, before))
    assert all(c["start"] - b <= presentation.MAX_START_DELAY + presentation.EARLY + 1e-9 for c, b in zip(out, before))
    assert all(out[i + 1]["start"] - out[i]["end"] >= reflow.MIN_GAP - 1e-9 for i in range(len(out) - 1))


def test_a_card_with_no_display_time_is_shown_within_the_limit():
    # both lines start together: the first card had zero length and the gate refused the episode
    cards = [_card("Go.", 10.0, 10.0), _card("Now, before they see us.", 10.0, 12.4)]
    out, stats = presentation._time_cards(cards, None)
    assert out[0]["end"] - out[0]["start"] >= presentation.MIN_VISIBLE
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)
    assert out[1]["start"] - (10.0 - presentation.LEAD_IN) <= presentation.MAX_START_DELAY + 1e-9
    assert stats["zero_shown"] == 1


def test_several_lines_on_one_moment_all_get_display_time():
    cards = [
        _card("Go.", 10.0, 10.0),
        _card("Now.", 10.0, 10.0),
        _card("Run!", 10.0, 10.3),
        _card("Come on, this way.", 14.0, 15.5),
    ]
    out, _ = presentation._time_cards(cards, None)
    assert all(c["end"] - c["start"] >= presentation.MIN_VISIBLE for c in out)
    assert all(b["start"] - a["end"] >= reflow.MIN_GAP - 1e-9 for a, b in zip(out, out[1:]))
    assert out[3]["start"] == pytest.approx(14.0 - presentation.LEAD_IN - presentation.EARLY)


def _words(*rows):
    return [{"text": t, "start": s, "end": e, "seg": i} for i, (t, s, e) in enumerate(rows)]


def test_a_late_card_past_the_slack_takes_its_own_words_back():
    """A run of short cards left the display 31 s behind; the next card, 29 s behind, was trusted."""
    words = _words(("Alpha.", 100.0, 100.6), ("Bravo.", 104.0, 104.6))
    cards = [
        {"text": "Alpha.", "start": 131.0, "end": 131.8},
        {"text": "Bravo.", "start": 132.0, "end": 132.8},
    ]
    out, _ = presentation.restructure(cards, words)
    assert [c["start"] for c in out] == pytest.approx(
        [100.0 - presentation.LEAD_IN - presentation.EARLY, 104.0 - presentation.LEAD_IN - presentation.EARLY]
    )


def test_an_unmapped_late_card_ends_before_the_next_line_is_spoken():
    words = _words(("Alpha.", 100.0, 100.6), ("Bravo.", 110.0, 110.6))
    cards = [
        {"text": "Alpha.", "start": 100.0, "end": 100.8},
        {"text": "Something else entirely.", "start": 120.0, "end": 121.5},
        {"text": "Bravo.", "start": 121.6, "end": 122.4},
    ]
    out, report = presentation.restructure(cards, words)
    assert report["unmapped_cards"] == 1
    assert 100.6 <= out[1]["start"] < out[1]["end"] <= out[2]["start"]
    assert out[2]["start"] == pytest.approx(110.0 - presentation.LEAD_IN)


def test_an_unmapped_card_already_in_order_keeps_its_time():
    words = _words(("Alpha.", 100.0, 100.6), ("Bravo.", 110.0, 110.6))
    cards = [{"text": "Something else.", "start": 105.0, "end": 106.5, "speech_start": 105.0, "speech_end": 106.5}]
    assert presentation.order_speech(cards, [None], [None], words) == [None]
    assert cards[0]["speech_start"] == 105.0


def test_a_gap_of_half_a_second_is_closed():
    # 12 film frames are 0.5005 s; a limit of 0.50 left gaps of exactly half a second open
    first = _card("We should go now.", 10.0, 11.5)
    cards = [first, _card("Right behind you.", 11.5 + reflow.LINGER + 0.5 + presentation.LEAD_IN, 13.9)]
    out, stats = presentation._time_cards(cards, None)
    assert stats["gaps_chained"] == 1
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)
