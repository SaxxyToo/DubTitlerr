"""Unit tests for mechanics.py: one firing case and one clean case per rule.

The clean cases are the point. Every rule here may only touch typography, so a line the
official captions would ship (proper punctuation, capital after a period, no stray spaces)
must come back untouched -- that is what stops a later mechanics pass from rewriting text.
"""

import pytest

from dubtitlerr.pipeline import mechanics as m

# --- each rule: it fires ----------------------------------------------------


def test_caps_after_period_fires():
    assert m.audit("He left. she stayed.")["caps_after_period"][1] == "He left. She stayed."


def test_caps_after_period_skips_abbreviations():
    assert "caps_after_period" not in m.audit("Mr. smith arrived at 5 p.m. on time.")


def test_comma_run_fires():
    assert m.audit("Wait,,, no.")["comma_run"][1] == "Wait, no."


def test_space_before_punct_fires():
    assert m.audit("I said go , now .")["space_before_punct"][1] == "I said go, now."


def test_missing_space_after_punct_fires():
    assert m.audit("What?Nothing.")["missing_space_after_punct"][1] == "What? Nothing."


def test_missing_space_after_punct_leaves_times_and_numbers():
    assert "missing_space_after_punct" not in m.audit("It was 12:30 and 1,000 people.")


def test_double_space_fires():
    assert m.audit("two  spaces")["double_space"][1] == "two spaces"


def test_lone_lower_i_fires():
    assert m.audit("i think i'm right")["lone_lower_i"][1] == "I think I'm right"


def test_uppercase_i_inside_word_fires():
    assert m.audit("whIch way?")["uppercase_i_inside_word"][1] == "which way?"


def test_double_apostrophe_fires():
    assert m.audit("''hello''")["double_apostrophe"][1] == "'hello'"


def test_ellipsis_run_fires():
    assert m.audit("well...")["ellipsis_run"][1] == "well\u2026"


def test_ellipsis_overlong_fires():
    assert m.audit("well....")["ellipsis_overlong"][1] == "well\u2026"


def test_leading_dots_fires():
    assert m.audit("...and then")["leading_dots"][1] == "and then"


def test_double_greater_fires():
    assert m.audit(">>next line")["double_greater"][1] == "next line"


def test_paren_space_fires():
    assert m.audit("( yes )")["paren_space"][1] == "(yes)"


def test_unclosed_italic_fires_on_html():
    assert m.is_unclosed_italic("<i>hello")


def test_unclosed_italic_balanced_html_is_quiet():
    assert not m.is_unclosed_italic("<i>hello</i>")


def test_ass_italic_is_not_flagged():
    # \i1 is scoped to its own event in ASS: unclosed is normal and renders correctly.
    assert not m.is_unclosed_italic(r"{\i1}hello")


# --- the control: text the official captions would ship stays clean ---------


@pytest.mark.parametrize(
    "line",
    [
        "I don't know what you're talking about.",
        "Wait\u2026 what did you say?",
        "- Where are we going?\n- Home.",
        "Mr. Tanaka left at 5 p.m.",
        "It costs $1,000. Nothing more.",
        "That's 12:30, not 1:00.",
        'She said, "I\'ll be there."',
    ],
)
def test_caption_shaped_lines_are_untouched(line):
    assert m.audit(line) == {}


# --- tags and breaks are not text -----------------------------------------


def test_override_tags_are_never_rewritten():
    text = r"{\pos(960,930)\fs80}go , now ."
    assert m.audit(text)["space_before_punct"][0].endswith("go , now .")


def test_break_splits_the_runs():
    # The lowercase "and" follows a break, not a sentence end, so nothing capitalises it.
    assert "caps_after_period" not in m.audit(r"Done.\Nand then")


def test_per_character_typesetting_is_skipped():
    # A fansub sign, one character per block: the "i" is a glyph, not the pronoun.
    chars = "".join(r"{*\c&HDAE5E8&}" + ch for ch in "ir al")
    text = r"{\fad(150,150)\pos(960,1020)\blur0.6}A " + chars
    assert m.is_typeset(text)
    assert m.audit(text) == {}
    assert m.apply(text) == (text, {})


def test_a_song_card_is_not_typeset():
    # Our own italics wrapper: two blocks, ordinary prose inside.
    text = r"{\i1}♪ i am the one ♪{\i0}"
    assert not m.is_typeset(text)
    assert m.apply(text, only=("lone_lower_i",))[0] == r"{\i1}♪ I am the one ♪{\i0}"


def test_a_positioned_dialogue_card_is_not_typeset():
    text = r"{\pos(960,930)}i think so"
    assert not m.is_typeset(text)
    assert m.apply(text, only=("lone_lower_i",))[0] == r"{\pos(960,930)}I think so"


def test_rule_names_cover_every_rule():
    assert len(m.rule_names()) == len(m.RULES) + 1
    assert m.ITALIC_RULE in m.rule_names()


# --- applying, not just reporting -------------------------------------------


def test_apply_keeps_tags_and_breaks():
    text = r"{\pos(960,930)\fs80}go , now .\Nand  again"
    fixed, counts = m.apply(text)
    assert fixed == r"{\pos(960,930)\fs80}go, now.\Nand again"
    assert counts == {"space_before_punct": 1, "double_space": 1}


def test_apply_skips_report_only_rules():
    # "through. the crowd" is a stray period, not a casing defect: capitalising hides it.
    text = "a big attack through. the crowd"
    assert m.apply(text) == (text, {})


def test_report_only_rules_still_report():
    assert "caps_after_period" in m.audit("a big attack through. the crowd")


def test_apply_only_runs_the_named_rules():
    text = "go , now . and i"
    fixed, counts = m.apply(text, only=("lone_lower_i",))
    assert fixed == "go , now . and I"
    assert counts == {"lone_lower_i": 1}


def test_apply_is_idempotent():
    text = r"{\i1}i  don't , know... ."
    once, _ = m.apply(text)
    twice, counts = m.apply(once)
    assert twice == once
    assert counts == {}


def test_apply_leaves_caption_text_alone():
    text = r"- Where are we going?\N- Home."
    assert m.apply(text) == (text, {})


def test_the_rules_leave_decimals_titles_and_abbreviations_alone():
    for text in ("He carried a .45 pistol.", "Re:Zero is on.", "The other one, i.e. this one.", "The U.S. Army is here."):
        assert m.apply(text) == (text, {}), text
