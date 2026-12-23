"""#650: a card goes on two lines from about 32 characters, as the official dub captions do."""

import pytest

from dubtitlerr.pipeline import presentation, reflow


def test_a_card_that_fits_one_line_is_broken_when_it_is_long():
    text = "We should leave now, before they come."  # 38 characters
    assert presentation._wrap_card(text) == "We should leave now,\nbefore they come."


def test_a_short_card_stays_on_one_line():
    text = "We should leave now, my friend."
    assert len(text) <= presentation.ONE_LINE_MAX
    assert presentation._wrap_card(text) == text


def test_a_card_with_no_good_break_stays_on_one_line():
    text = "Congratulations Alexander Hamiltonian."
    assert presentation.ONE_LINE_MAX < len(text) <= reflow.MAX_LINE
    assert presentation._wrap_card(text) == text


def test_a_speaker_line_is_never_broken_again():
    text = "- We should leave now, before they come.\n- I know."
    assert presentation._wrap_card(text) == text


@pytest.mark.parametrize("n", [33, 38, 42])
def test_other_steps_still_wrap_only_past_the_line_limit(n):
    text = ("word " * 9)[:n].strip()
    assert "\n" not in reflow.wrap_balance(text)
