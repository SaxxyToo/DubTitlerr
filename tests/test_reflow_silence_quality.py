"""v17 quality pass: measured-pause splits and leading-silence start trims.

Two live complaints shared one root -- a word's whisper span stretches into the
silence BEFORE it is spoken:

* the splitter's largest-gap tier fired on the timestamp artifact this leaves behind
  and cut after the leading word, shipping it alone ("Himmel" on its own card while
  the rest of the sentence arrived when the speaking actually started);
* the card's own start sat through a second of silence the audio does not fill
  ("cards appear too soon").

With VAD measurement data, splits must be CONFIRMED pauses and starts are trimmed
onto measured speech onsets. Without data, the pre-feature behavior is preserved.
"""

import pytest

from dubtitlerr.pipeline import reflow, restoration

SEGMENTS = [{"start": 0.0, "end": 400.0, "text": ""}]


def w(start, end, text):
    return {"start": start, "end": end, "text": text, "prob": 0.9, "seg": 0}


def frieren_words():
    """The S01E01 shape: 'Himmel' first, then the list spoken densely after it.

    The leading word's span (209.34-210.59) stretches into the silence before the
    dub actually sounds it (~210.5); the rest of the sentence follows continuously.
    The whole span is 7.26 s, over MAX_DUR, forcing a split.
    """
    return [
        w(209.34, 210.59, "Himmel"),
        w(210.90, 211.35, "the"),
        w(211.40, 211.85, "Hero"),
        w(211.90, 212.35, "Eisen"),
        w(212.40, 212.85, "the"),
        w(212.90, 213.35, "Warrior"),
        w(213.40, 213.85, "Heiter"),
        w(213.90, 214.35, "the"),
        w(214.40, 214.85, "Priest"),
        w(214.90, 215.35, "and"),
        w(215.40, 215.85, "the"),
        w(215.90, 216.60, "elder"),
    ]


def test_an_unmeasured_word_gap_does_not_ship_the_leading_word_alone():
    """No VAD data (or a gap no silence overlaps) -> tier 1 must reject the artifact
    gap; the split lands on character balance and the first card holds real words."""
    cards = reflow.reflow(frieren_words(), SEGMENTS, silences=[])
    assert len(cards) >= 2, cards
    first = cards[0]["text"].replace("\n", " ")
    assert len(first.split()) >= 2, f"leading word shipped alone: {first!r}"
    assert "Himmel" in first


def test_a_measured_pause_still_splits_there():
    """When the audio DOES hold a pause at that gap, the split honors it (a solo
    reaction word on a real beat is legitimate subtitling)."""
    silences = [{"start": 210.59, "end": 210.90}]
    cards = reflow.reflow(frieren_words(), SEGMENTS, silences=silences)
    assert cards[0]["text"].replace("\n", " ").strip() == "Himmel", cards[0]["text"]


def test_leading_silence_moves_the_card_start_to_the_speech_onset():
    """The 'Himmel' card must not display through the silence before the word."""
    silences = [{"start": 209.50, "end": 210.40}]
    cards = reflow.reflow(frieren_words(), SEGMENTS, silences=silences)
    assert round(cards[0]["start"], 2) == pytest.approx(210.40, abs=0.02), cards[0]
    assert cards[0]["end"] > cards[0]["start"]


def test_a_trim_does_not_jump_over_a_word_spoken_before_the_pause():
    """A pause that begins well after the card start means the first word was heard before it
    (whisper stretched its end across the pause): the card keeps its start."""
    silences = [{"start": 209.95, "end": 210.40}]  # 0.73 s of sound before the pause
    cards = reflow.reflow(frieren_words(), SEGMENTS, silences=silences)
    assert cards[0]["start"] < 209.5, cards[0]["start"]


def test_without_silences_the_start_is_left_alone():
    cards = reflow.reflow(frieren_words(), SEGMENTS, silences=None)
    assert cards[0]["start"] < 210.0, cards[0]["start"]


def test_a_trim_longer_than_the_bound_is_refused():
    """A silence reaching far past the start (an unmeasured stretch, e.g. a music
    bed) must not move the card: the bound keeps the rule from eating displays."""
    silences = [{"start": 209.50, "end": 212.00}]
    cards = reflow.reflow(frieren_words(), SEGMENTS, silences=silences)
    assert cards[0]["start"] < 210.0, cards[0]["start"]


def test_pronoun_capitalization():
    assert restoration.capitalize_pronouns("Consider my advanced age i'm sure, i think.") == (
        "Consider my advanced age I'm sure, I think."
    )
    assert restoration.capitalize_pronouns("i'd have said the same, and i've seen worse.") == (
        "I'd have said the same, and I've seen worse."
    )
    # Latin abbreviation and ordinary words starting with i are untouched
    assert restoration.capitalize_pronouns("the i.e. case, it's fine, into it.") == ("the i.e. case, it's fine, into it.")


def test_pronoun_capitalization_preserves_turn_markers():
    assert restoration.capitalize_pronouns("- i will.\n- i know.") == "- I will.\n- I know."


def test_no_measurement_data_never_cuts_on_a_raw_word_gap():
    """v0.5.0: a sweep rebuilt a batch while the silence measurement was empty, and the
    pre-feature fallback fired tier 1 on raw timestamp slack -- one-word cards again
    ('Long-range' alone, 'Frieren,' alone). With no measurement the splitter must fall
    to the clause/balance tiers and keep the text on whole cards."""
    cards = reflow.reflow(frieren_words(), SEGMENTS, silences=None)
    first = cards[0]["text"].replace("\n", " ")
    assert len(first.split()) >= 2, f"raw gap shipped the leading word alone: {first!r}"
