#!/usr/bin/env python3
"""The word-span sanity guard (word_span.sanitise): acceptance cases and contract.

Case (a) is the exact stored-artifact ghost that started this -- {"text": " it's",
"start": 1.62, "end": 12.0, "prob": 0.068}, one word stretched 10.4 s -- and case (c)
the 30 s decode-window ghost ("Oh," 0->30, p 0.05). The two must land on DIFFERENT
branches: the stretched word keeps its text with a clamped start, the decode-window
noise is dropped. That split is the whole contract, so it is pinned here first.
"""

import os

import pytest

from dubtitlerr.pipeline import card_split, qc, reflow, word_span

LINE_REAL_START = 11.4  # where the " it's" line is actually spoken in the artifact


def _its_line():
    """The exact case: the stored ghost word (its fields are the artifact's own) plus
    the line's real words. Those real words define where the line is spoken -- 11.4 s,
    the bar the acceptance case asserts against -- and provide the kept word the clamp
    anchors on, exactly as in the artifact the example was taken from."""
    return [
        {"text": " it's", "start": 1.62, "end": 12.0, "prob": 0.068, "seg": 0},
        {"text": "fine", "start": 11.4, "end": 11.72, "prob": 0.97, "seg": 0},
        {"text": "now!", "start": 11.72, "end": 11.95, "prob": 0.95, "seg": 0},
    ]


# --- (a) the exact ' it's' 1.62->12.0 p=0.068 case ------------------------------


def test_the_stretched_its_ghost_is_clamped_not_dropped():
    """The word text survives (clamped, not dropped) and nothing it feeds starts
    before ~11.4 -- the line's real start. The ghost's clamped start is the kept word
    before its end ("now!" ends 11.95) and the 1.5 s lookback, whichever is later."""
    words = _its_line()
    rec = qc.Recorder()
    out = word_span.sanitise(words, rec=rec)

    texts = [w["text"] for w in out]
    assert " it's" in texts, "the ghost's text must survive, clamped"
    assert rec.counters["dropped_ghost_span"] == 0
    assert rec.counters["clamped_ghost_span"] == 1

    ghost = out[texts.index(" it's")]
    assert ghost["start"] == pytest.approx(11.95)  # max(prev kept end 11.95, end-1.5=10.5)
    assert ghost["end"] == 12.0
    assert min(w["start"] for w in out) >= LINE_REAL_START - 1e-6

    cards = reflow.reflow(out, [], audio_duration=20.0)
    assert cards
    assert min(c["start"] for c in cards) >= LINE_REAL_START


# --- (b) a high-prob stretched word --------------------------------------------


def test_a_high_prob_stretched_word_is_clamped_and_kept():
    """'dragon' 8.5->13.16 at p 0.97 is real text with a bad span: clamped onto the
    1.5 s lookback, kept."""
    rec = qc.Recorder()
    out = word_span.sanitise([{"text": "dragon", "start": 8.5, "end": 13.16, "prob": 0.97, "seg": 0}], rec=rec)

    assert [w["text"] for w in out] == ["dragon"]
    assert out[0]["start"] == pytest.approx(13.16 - 1.5)
    assert out[0]["end"] == 13.16
    assert rec.counters["clamped_ghost_span"] == 1
    assert rec.counters["dropped_ghost_span"] == 0


# --- (c) a 30s-span p<0.10 ghost -----------------------------------------------


def test_a_thirty_second_low_prob_ghost_is_dropped():
    """'Oh,' 0->30 at p 0.05 is whisper noise pinned at the decode-window boundary:
    near-zero confidence stretched across a whole 30 s window is not mistimed text,
    it is invented text, and it is dropped."""
    rec = qc.Recorder()
    out = word_span.sanitise([{"text": "Oh,", "start": 0.0, "end": 30.0, "prob": 0.05, "seg": 0}], rec=rec)

    assert out == []
    assert rec.counters["dropped_ghost_span"] == 1
    assert rec.counters["clamped_ghost_span"] == 0


def test_the_suspect_word_text_survives_when_the_span_is_below_the_window():
    """The (a)/(c) split in one assertion: same low confidence, but a 10.4 s span is
    a mistimed word while a 30 s span is noise. Only the latter is dropped."""
    kept = word_span.sanitise([{"text": " it's", "start": 1.62, "end": 12.0, "prob": 0.068, "seg": 0}])
    assert [w["text"] for w in kept] == [" it's"]


# --- (d) normal words are untouched --------------------------------------------


def test_normal_words_are_untouched():
    words = [
        {"text": "Hello", "start": 1.0, "end": 1.3, "prob": 0.9, "seg": 0},
        {"text": " there.", "start": 1.35, "end": 1.6, "prob": 0.95, "seg": 0},
        {"text": "Exactly", "start": 2.0, "end": 4.5, "prob": 0.9, "seg": 1},  # span == MAX_SPAN
    ]
    rec = qc.Recorder()
    out = word_span.sanitise(words, rec=rec)
    assert out == words  # content-identical, nothing counted
    assert rec.counters["dropped_ghost_span"] == rec.counters["clamped_ghost_span"] == 0


# --- (e) end to end: no card starts before the line's real start ----------------


def test_no_card_inherits_a_start_from_a_leading_stretched_ghost():
    """End to end through the card build: with the guard no card starts before the
    line's real start (11.4 s); without it the ghost's own start (1.62) becomes the
    card's start -- the bug being fixed ("words showing up way before spoken")."""
    words = _its_line()
    guarded = reflow.reflow(word_span.sanitise(words), [], audio_duration=20.0)
    assert all(c["start"] >= LINE_REAL_START for c in guarded)

    raw = reflow.reflow(words, [], audio_duration=20.0)  # no guard: the bug
    assert min(c["start"] for c in raw) < LINE_REAL_START


# --- contract -----------------------------------------------------------------


def test_sanitize_is_pure_words_in_words_out():
    """Layer 2 of the timing fix composes AFTER this one on the returned list, so the
    function must be a clean words-in/words-out and never mutate what it was given."""
    words = _its_line()
    snapshot = [dict(w) for w in words]
    out = word_span.sanitise(words)

    assert words == snapshot, "the input list must never be mutated"
    assert out is not words
    assert all(a is not b for a, b in zip(out, words))
    assert [w["text"] for w in out] == [w["text"] for w in words]  # order preserved


def test_a_bare_ghost_with_no_kept_predecessor_falls_back_to_the_lookback():
    """With no kept word before its end, the exact case clamps to end-1.5 = 10.5 s.
    The acceptance bar (~11.4) comes from the predecessor anchor, not from here."""
    out = word_span.sanitise([{"text": " it's", "start": 1.62, "end": 12.0, "prob": 0.068, "seg": 0}])
    assert out[0]["start"] == pytest.approx(10.5)
    assert out[0]["end"] == 12.0


def test_the_clamp_never_moves_a_start_after_the_words_end():
    """A kept word ending exactly where the ghost ends would push the clamp to the
    end itself; "never after end" caps it there (a zero span, not a negative one)."""
    out = word_span.sanitise(
        [
            {"text": "a", "start": 11.0, "end": 12.0, "prob": 0.9, "seg": 0},
            {"text": "ghost", "start": 1.62, "end": 12.0, "prob": 0.5, "seg": 0},
        ]
    )
    ghost = out[1]
    assert ghost["start"] == 12.0
    assert ghost["start"] <= ghost["end"]


def test_a_dropped_word_sets_no_clamp_anchor():
    """Only KEPT words anchor the clamp: the dropped 30 s ghost must not push its
    neighbour's clamped start past the lookback."""
    out = word_span.sanitise(
        [
            {"text": "Oh,", "start": 0.0, "end": 30.0, "prob": 0.05, "seg": 0},  # dropped
            {"text": "dragon", "start": 1.0, "end": 31.0, "prob": 0.5, "seg": 0},  # clamped
        ]
    )
    assert [w["text"] for w in out] == ["dragon"]
    assert out[0]["start"] == pytest.approx(31.0 - 1.5)  # not max(30.0, 31.0-1.5)


def test_words_without_timings_pass_through_untouched():
    """punctuation.restore can insert a word with no timing of its own; the guard has
    no span to judge and must leave it for reflow._normalize to time."""
    untimed = {"text": " fine", "start": None, "end": None, "prob": 0.9, "seg": 0}
    out = word_span.sanitise(
        [
            {"text": "It's", "start": 1.0, "end": 1.3, "prob": 0.9, "seg": 0},
            untimed,
            {"text": "ghost", "start": 1.62, "end": 12.0, "prob": 0.068, "seg": 0},
        ]
    )
    assert out[1] == untimed
    assert out[2]["start"] == pytest.approx(10.5)  # anchored on the last timed word's end


def test_a_missing_prob_is_unknown_not_noise():
    """A word whose prob the artifact never recorded is clamped, never deleted --
    the read_words rule for unrecorded fields, applied to the guard's one threshold."""
    out = word_span.sanitise([{"text": "Oh,", "start": 0.0, "end": 30.0, "seg": 0}])
    assert [w["text"] for w in out] == ["Oh,"]
    assert out[0]["start"] == pytest.approx(28.5)


# --- integration points --------------------------------------------------------


def test_the_guard_runs_before_reflow_in_the_text_tier():
    """The load-bearing ordering: sanitise BEFORE any duration/segmentation analysis
    downstream (reflow splits and times cards from these words), and on the stored
    list, so a replay derives the same cards as a fresh run with no ASR."""
    src = open(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dubtitlerr", "pipeline", "generate.py")
    ).read()
    assert "word_span.sanitise(words, rec=rec)" in src
    assert src.index("word_span.sanitise(") < src.index("reflow.reflow(")


def test_card_split_words_are_sanitised_before_the_cut_is_aligned():
    """The cut writers (repair.process, review_apply.apply_episode) derive a split's
    duration from word spans; the window they see must already be guarded."""
    got = card_split.card_words({"words": _its_line()}, 1.0, 12.5)
    assert got is not None
    assert min(w["start"] for w in got) >= LINE_REAL_START - 1e-6
    assert [w["text"] for w in got][0] == " it's"  # clamped, not dropped


def test_a_window_of_nothing_but_noise_reads_as_no_word_data():
    """card_words' contract: no safe alignment -> None -> the proportional fallback."""
    ghost = [{"text": "Oh,", "start": 0.0, "end": 30.0, "prob": 0.05, "seg": 0}]
    assert card_split.card_words({"words": ghost}, 0.0, 30.0) is None
