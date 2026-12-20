"""#283: a card too short to read takes time from what follows, by at most MAX_START_DELAY."""

import pytest

from dubtitlerr.pipeline import presentation, reflow


def _card(text, s, e):
    return {"text": text, "speech_start": s, "speech_end": e}


def test_a_short_card_pushes_the_next_start_later_and_reaches_the_minimum():
    cards = [_card("Go.", 10.0, 10.2), _card("Now, before they see us.", 10.6, 12.4)]
    out, stats = presentation._time_cards(cards, None, None)
    assert out[0]["end"] - out[0]["start"] == pytest.approx(presentation.MIN_CARD)
    assert out[1]["start"] - out[0]["end"] == pytest.approx(reflow.MIN_GAP)
    assert out[1]["start"] > 10.6 - presentation.LEAD_IN  # later than its own lead-in, never earlier
    assert stats["short_lengthened"] == 1 and stats["starts_delayed"] == 1


def test_no_start_moves_more_than_the_limit():
    # the follower starts almost at once: reaching the minimum would delay it past the limit
    cards = [_card("Go.", 10.0, 10.1), _card("Now.", 10.15, 10.4)]
    out, stats = presentation._time_cards(cards, None, None)
    assert out[1]["start"] == pytest.approx(10.15 - presentation.LEAD_IN)
    assert out[0]["end"] - out[0]["start"] < presentation.MIN_CARD
    assert stats["short_unfixable"] == 1 and stats["starts_delayed"] == 0


def test_a_shift_past_the_media_end_is_not_made():
    cards = [_card("Go.", 10.0, 10.2), _card("Now.", 10.6, 10.9)]
    out, stats = presentation._time_cards(cards, 10.75, None)
    assert out[1]["start"] == pytest.approx(10.6 - presentation.LEAD_IN)
    assert stats["short_unfixable"] == 1


def test_a_card_that_already_meets_the_minimum_moves_nothing():
    cards = [_card("We should go now.", 10.0, 11.5), _card("Right behind you.", 12.0, 13.2)]
    out, stats = presentation._time_cards(cards, None, None)
    assert [c["start"] for c in out] == pytest.approx([10.0 - presentation.LEAD_IN, 12.0 - presentation.LEAD_IN])
    assert stats["short_lengthened"] == 0 and stats["starts_delayed"] == 0


def test_starts_only_ever_move_later():
    cards = [_card("Go.", 10.0, 10.2), _card("Now.", 10.5, 10.8), _card("Run, all of you, now.", 11.3, 13.0)]
    before = [c["speech_start"] - presentation.LEAD_IN for c in cards]
    out, _ = presentation._time_cards(cards, None, None)
    assert all(c["start"] >= b - 1e-9 for c, b in zip(out, before))
    assert all(c["start"] - b <= presentation.MAX_START_DELAY + 1e-9 for c, b in zip(out, before))
    assert all(out[i + 1]["start"] - out[i]["end"] >= reflow.MIN_GAP - 1e-9 for i in range(len(out) - 1))
