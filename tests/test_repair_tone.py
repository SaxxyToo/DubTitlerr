"""A sentence-type change is a tone judgement: label it, do not hide it."""

from dubtitlerr.pipeline import repair


def test_period_to_question_is_labelled():
    assert repair._terminal_tone_change("Did you say something.", "Did you say something?") == "?"


def test_exclamation_to_question_is_labelled():
    assert repair._terminal_tone_change("Cerebral!", "Cerebral?") == "?"


def test_question_to_period_is_labelled():
    assert repair._terminal_tone_change("The what?", "The what.") == "."


def test_same_mark_is_not_a_tone_change():
    assert repair._terminal_tone_change("Okay.", "Okay.") == ""
    assert repair._terminal_tone_change("Okay", "Okay.") == ""  # adding a first mark is not a TYPE change


def test_any_other_edit_is_not_labelled():
    assert repair._terminal_tone_change("Okay,", "Okay.") == ""  # comma to period, different interior
    assert repair._terminal_tone_change("i'm sure.", "I'm sure?") == ""  # case change rides along
    assert repair._terminal_tone_change("", "?") == ""
    assert repair._terminal_tone_change("a, b.", "a b?") == ""  # an interior mark differs too


def test_trailing_space_does_not_defeat_it():
    assert repair._terminal_tone_change("Hold on.  ", "Hold on?") == "?"
