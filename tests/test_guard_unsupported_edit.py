"""#293: a rewrite with nothing from the reference behind it may substitute, not delete or add."""

import pytest

from dubtitlerr.pipeline.guards import chain

GLOSS = {"names": [], "phrases": [], "token_fixes": {}, "phrase_fixes": {}, "show": "x"}


def test_a_pure_deletion_without_the_reference_is_refused():
    assert chain.unsupported_edit("So we really should go back now.", "So we should go back now.", "We must return.")
    assert chain.unsupported_edit("Well, I think it works.", "I think it works.", "")


def test_a_longer_line_with_no_reference_word_is_refused():
    assert chain.unsupported_edit("Go back now.", "Go back home now.", "Return at once.")


def test_a_word_from_the_reference_is_a_borrow_and_passes():
    assert not chain.unsupported_edit("Go back now.", "Go back home now.", "Head home now.")


def test_a_deletion_is_refused_even_when_the_reference_lacks_the_word():
    # no word is added, so nothing is borrowed: the measured rule (#293) counts this as the model's own edit
    assert chain.unsupported_edit("Bring the red lantern.", "Bring the lantern.", "Bring the lantern.")


def test_same_length_substitutions_pass():
    assert not chain.unsupported_edit("He strike with your blade.", "He strikes with your blade.", "")
    assert not chain.unsupported_edit("we leave at dawn", "we leave at noon", "")


def test_contractions_punctuation_and_glyphs_pass():
    assert not chain.unsupported_edit("I do not know.", "I don't know.", "")
    assert not chain.unsupported_edit("I don't know", "I do not know.", "")
    assert not chain.unsupported_edit("its fine", "It’s fine.", "")
    assert not chain.unsupported_edit("wait here", "Wait here.", "")


def test_a_deletion_that_also_replaces_is_not_a_pure_deletion():
    assert not chain.unsupported_edit("We go to the old mill now.", "We go to the mill today.", "")


def test_empty_inputs_pass():
    assert not chain.unsupported_edit("", "Hello.", "")
    assert not chain.unsupported_edit("Hello.", "", "")


def test_the_gate_records_the_refusal():
    # under a dub reference content_drop stands aside, so this guard is what refuses a bare deletion
    ref = "I think it really works now."
    name = chain.rejecting_guard("Well, I think it works now.", "I think it works now.", ref, 3.0, GLOSS, ref_role="dub")
    assert name == "unsupported_edit"
    assert chain.rejecting_guard("Go back now.", "Go back there now.", "Return.", 3.0, GLOSS) == "unsupported_edit"


def test_asr_debris_removal_still_ships():
    assert not chain.unsupported_edit("You've You've got to go.", "You've got to go.", "")
    assert not chain.unsupported_edit("th warted", "warted", "")
    assert not chain.unsupported_edit("gi give it back", "give it back", "")
    assert chain.unsupported_edit("You've really got to go.", "You've got to go.", "")


@pytest.mark.parametrize(
    "orig, new",
    [
        ("we were ready to go", "were ready to go"),
        ("he heard it too", "heard it too"),
        ("I imagine so", "imagine so"),
        ("I need 3 of them", "I need of them"),
        ("Mr Tanaka is here", "Tanaka is here"),
    ],
)
def test_a_real_word_digit_or_abbreviation_is_not_debris(orig, new):
    assert chain.unsupported_edit(orig, new, "")


def test_a_respacing_is_not_a_rewrite():
    assert not chain.unsupported_edit("Vanderdecken is here.", "Van der Decken is here.", "")


def test_an_added_glossary_name_is_supported():
    gloss = dict(GLOSS, names=["Kouzuki Momonosuke"])
    assert not chain.unsupported_edit("Momonosuke is here.", "Kouzuki Momonosuke is here.", "", gloss)
    assert chain.unsupported_edit("Momonosuke is here.", "Kouzuki Momonosuke is here.", "", GLOSS)
