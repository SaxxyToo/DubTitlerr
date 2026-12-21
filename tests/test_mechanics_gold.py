"""Tests for tools/mechanics_gold.py: the two metrics, on texts built for the purpose.

The metrics decide whether a version bump is worth a library re-run, so their arithmetic has
to be checkable without the media: the alignment is the library's, the counting is ours, and
the counting is what these tests pin.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

rapidfuzz = pytest.importorskip("rapidfuzz", reason="tools/gold needs rapidfuzz (dev-side)")

from rapidfuzz.distance import Levenshtein as Lev  # noqa: E402

from tools import mechanics_gold as mg  # noqa: E402


def test_tokens_strip_override_blocks():
    text = r"{\i1}I am {\pos(960,930)\fs80}i"
    assert mg.tokens_with_case(text) == ["I", "am", "i"]


def test_tokens_split_hard_breaks():
    assert mg.tokens_with_case(r"one\Ntwo") == ["one", "two"]


def test_pronoun_error_is_counted_once():
    got = mg.measure("i think i'm right", "I think I'm right", Lev)
    assert got["pronoun_errors"] == 1  # the bare pronoun; "i'm" is a different token
    assert got["aligned"] == 4


def test_capital_agreement_counts_matching_case():
    got = mg.measure("i think i'm right", "I think I'm right", Lev)
    assert got["caps_agree"] == 2  # "think" and "right"; the two pronouns disagree


def test_already_capitalised_text_has_no_errors():
    got = mg.measure("I think I'm right", "I think I'm right", Lev)
    assert got["pronoun_errors"] == 0
    assert got["caps_agree"] == got["aligned"] == 4


def test_caption_i_where_we_wrote_something_else_is_not_a_pronoun_error():
    got = mg.measure("you think I'm right", "I think I'm right", Lev)
    assert got["pronoun_errors"] == 0


def test_the_pass_clears_the_errors_it_owns():
    from dubtitlerr.pipeline import mechanics

    our = "i think i'm right"
    fixed, _counts = mechanics.apply(our)
    assert mg.measure(fixed, "I think I'm right", Lev)["pronoun_errors"] == 0
