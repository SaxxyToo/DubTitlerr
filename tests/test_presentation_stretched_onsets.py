"""#290: a segment's stretched first word after a pause keeps only its last half second."""

import pytest

from dubtitlerr.pipeline import presentation


def _w(text, start, end, seg):
    return {"text": text, "start": start, "end": end, "seg": seg, "prob": 0.9}


def test_a_stretched_first_word_after_a_pause_starts_half_a_second_before_its_end():
    words = [_w("Done.", 1.0, 1.4, 0), _w("Wait", 3.0, 4.6, 1), _w("for", 4.6, 4.8, 1)]
    out = presentation.trim_stretched_onsets(words)
    assert out[1]["start"] == pytest.approx(4.6 - presentation.ONSET_KEEP)
    assert out[1]["end"] == 4.6
    assert out[0] == words[0] and out[2] == words[2]
    assert words[1]["start"] == 3.0  # input untouched


@pytest.mark.parametrize(
    "words",
    [
        [_w("Done.", 1.0, 1.4, 0), _w("Wait", 3.0, 4.6, 0)],  # same segment
        [_w("Done.", 1.0, 2.4, 0), _w("Wait", 3.0, 4.6, 1)],  # pause under ONSET_GAP
        [_w("Done.", 1.0, 1.4, 0), _w("Wait", 3.0, 3.5, 1)],  # word shorter than ONSET_STRETCH
    ],
)
def test_words_outside_the_rule_are_untouched(words):
    assert presentation.trim_stretched_onsets(words) == words


def test_the_first_word_of_the_file_has_no_pause_to_measure():
    words = [_w("Wait", 3.0, 4.6, 0)]
    assert presentation.trim_stretched_onsets(words) == words


def test_untimed_words_are_skipped_and_kept():
    words = [_w("Done.", 1.0, 1.4, 0), {"text": ",", "seg": 1}, _w("Wait", 3.0, 4.6, 1)]
    out = presentation.trim_stretched_onsets(words)
    assert out[1] == words[1]
    assert out[2]["start"] == pytest.approx(4.1)


def test_clean_word_times_applies_the_rule_after_the_silence_snap():
    words = [_w("Done.", 1.0, 1.4, 0), _w("Wait", 3.0, 4.6, 1)]
    out = presentation.clean_word_times(words, None)
    assert out[1]["start"] == pytest.approx(4.1)
