"""Hardening: malformed adjudications, punctuation around a term, the two-letter minimum's documented behaviour."""

import pytest

from dubtitlerr.glossary import glossary


def base(**extra):
    return {"show": "S", "names": ["Zoro", "Nami"], "phrases": [], "hard_fixes": {}, **extra}


# ---- C: apply_results trusts nothing about an adjudication -------------- ---


# ---- D: a term with punctuation around it ------------------------------- ---


@pytest.fixture
def words(monkeypatch):
    monkeypatch.setattr(glossary, "_ORDINARY", {"castle", "government"})


@pytest.mark.parametrize(
    "term", ["castle", "Castle", "castle!", "castle.", "(castle)", "'castle'", "“castle”", "castle,", "-castle-", "castle2"]
)
def test_surrounding_non_letters_do_not_hide_an_ordinary_word(words, term):
    assert glossary.is_ordinary_word(term)


@pytest.mark.parametrize("term", ["Hancock!", "hancock", "", "!!!", "3", "---", "o'clock", "cast le"])
def test_names_and_non_words_are_not_ordinary(words, term):
    assert not glossary.is_ordinary_word(term)


def test_is_english_the_fuzzy_path_is_untouched(monkeypatch):
    monkeypatch.setattr(glossary, "_WORDS", {"castle"})
    assert glossary.is_english("castle") and not glossary.is_english("castle!")


# ---- the two-letter minimum is documented and flags rather than loses --- ---
