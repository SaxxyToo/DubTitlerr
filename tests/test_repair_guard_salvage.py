"""#570: a refused reply gives up only its fault; a known name in another form is no invention."""

import pytest

from dubtitlerr.pipeline import repair
from dubtitlerr.pipeline.guards.names import invents_name
from dubtitlerr.pipeline.guards.style import STYLE_CONTINUATION_BREAK, STYLE_CONTINUATION_CAP

GLOSS = {
    "names": ["Marcoh", "Shugen"],
    "phrases": ["Zhu Jin"],
    "token_fixes": {},
    "phrase_fixes": {},
    "protected": frozenset({"spiriflora"}),
}


@pytest.mark.parametrize(
    ("orig", "new", "invented"),
    [
        ("Marco's lab.", "Marcoh's lab.", False),
        ("the Marcos' lab.", "The Marcoh\u2019 lab.", False),
        ("Shugan-san, wait.", "Shugen-san, wait.", False),
        ("the spir iflora", "The Spiriflora", False),  # the subtitles use it; nobody has ruled on it yet
        ("it 's gone", "It's gone", False),
        ("i ll go", "I'll go", False),
        ("a smart man", "a Mar's man", True),  # the letters are inside another word, not words put together
        ("Don't go.", "Doesn't go.", True),  # not the same letters: another word
        ("Marco's lab.", "Marlow's lab.", True),
        ("Shugan-san, wait.", "Shogai-san, wait.", True),
    ],
)
def test_a_known_name_in_another_form_is_not_invented(orig, new, invented):
    assert invents_name(orig, new, GLOSS) is invented


@pytest.mark.parametrize(
    ("orig", "new", "cut"),
    [
        ("we crossed the brige", "we crossed the bridge.", "we crossed the bridge"),
        ("we crossed the brige,", "we crossed the bridge.", "we crossed the bridge,"),
        ('he said "the brige', 'he said "the bridge."', 'he said "the bridge"'),
        ('he said "the brige,"', 'he said "the bridge."', 'he said "the bridge,"'),
        ("we crossed the brige", "we crossed the bridge...", ""),  # an ellipsis is not cut to two dots
        ("we crossed the bridge", "We crossed the bridge.", ""),  # nothing else to keep
    ],
)
def test_an_added_full_stop_is_taken_off_and_the_rest_kept(orig, new, cut):
    assert repair._salvage_cut(orig, new, GLOSS, STYLE_CONTINUATION_BREAK, "and went on") == cut


def test_a_capital_and_a_full_stop_are_both_undone():
    got = repair._salvage_cut("waited by the brige", "Waited by the bridge.", GLOSS, STYLE_CONTINUATION_CAP, "for hours")
    assert got == "waited by the bridge"
    got = repair._salvage_cut("waited by the brige", "Waited by the bridge.", GLOSS, STYLE_CONTINUATION_CAP, "Then we left.")
    assert got == "waited by the bridge.", "the next card starts a sentence: the full stop is right"
