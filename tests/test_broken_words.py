"""Words the transcription server cut in two are put back together (#450)."""

import pytest

from dubtitlerr.core import artifact_store, broken_words, common
from dubtitlerr.pipeline import generate

WORDS = {"so", "make", "me", "my", "the", "moon", "a", "an", "airstrike", "on", "devoured", "you", "head", "band", "headband"}
WORDS |= {"break", "like", "that", "right", "decision", "i", "come", "back", "comeback", "just", "engineer", "ail"}


def _w(*rows):
    """(text, seg) rows, a quarter of a second each."""
    return [{"text": t, "start": i / 4, "end": (i + 1) / 4, "prob": 0.9 - i / 100, "seg": s} for i, (t, s) in enumerate(rows)]


def _join(*rows):
    return [w["text"] for w in broken_words.join(_w(*rows), WORDS.__contains__)]


@pytest.mark.parametrize(
    "rows, want",
    [
        # The old join stopped when the word before began with the same letters.
        ([(" make", 0), (" me", 0), (" m", 0), ("isa", 0)], [" make", " me", " misa"]),
        ([(" an", 0), (" a", 0), ("irstrike.", 0)], [" an", " airstrike."]),
        # Cut where one segment ends and the next begins.
        ([(" so", 0), (" dev", 0), ("oured", 1), (" you", 1)], [" so", " devoured", " you"]),
        ([(" the", 0), (" head", 0), ("band", 1)], [" the", " headband"]),
        ([(" so", 0), (" k", 0), ("ira", 1)], [" so", " kira"]),
        # The end is a word by itself, but the transcript has the whole one elsewhere.
        ([(" automail", 0), (" so", 0), (" autom", 0), ("ail", 1)], [" automail", " so", " automail"]),
    ],
)
def test_a_word_cut_in_two_is_joined(rows, want):
    assert _join(*rows) == want


@pytest.mark.parametrize(
    "rows",
    [
        [(" on", 0), (" the", 0), ("moon.", 0)],  # two words, only the space is missing
        [(" right", 0), ("decision", 1)],
        [(" so", 0), (" come,", 0), ("back", 1)],  # punctuation ended the first word
        [(" like", 0), ("ramen", 1)],  # an unknown word after a real one
        [(" we'll", 0), ("just", 1)],
        [(" automail", 0), ("engineer", 1)],
        [(" so", 0), (" k", 0), ("Ira", 1)],  # a capital starts a word
        [(" me", 0), (" m", 0), (" isa", 0)],  # it has its space
        [("make", 0), ("me", 0), ("m", 0), ("isa", 0)],  # a server that never sends spaces says nothing by leaving one out
        [(" 2", 0), ("3", 1)],
    ],
)
def test_separate_words_stay_apart(rows):
    assert _join(*rows) == [t for t, _s in rows]


def test_a_pause_keeps_two_segments_apart():
    words = _w((" so", 0), (" dev", 0), ("oured", 1))
    words[2]["start"] += 5
    assert len(broken_words.join(words, WORDS.__contains__)) == 3


def test_the_joined_word_spans_both_pieces_and_the_input_is_left_alone():
    words = _w((" so", 0), (" dev", 0), ("oured", 1))
    out = broken_words.join(words, WORDS.__contains__)
    assert (out[1]["start"], out[1]["end"], out[1]["seg"]) == (0.25, 0.75, 0)
    assert out[1]["prob"] == pytest.approx(0.88)
    assert words[1]["text"] == " dev"
    assert broken_words.join(out, WORDS.__contains__) == out


def _segment(text, *pieces):
    words = [{"word": p, "start": i / 4, "end": (i + 1) / 4, "probability": 0.9} for i, p in enumerate(pieces)]
    return {"start": 0.0, "end": len(pieces) / 4, "text": text, "words": words}


def test_pieces_are_joined_by_where_they_fall_in_the_segment():
    segs = [_segment(" I'm my Misa, them straight", " I", "'m", " my", " M", "isa", ",", " them", "straight")]
    _s, words = generate._map_endpoint_doc(segs, [])
    assert [w["text"] for w in words] == [" I'm", " my", " Misa,", " them", "straight"]


def test_a_new_transcript_joins_across_segments(monkeypatch):
    monkeypatch.setattr("dubtitlerr.glossary.glossary.is_ordinary_word", WORDS.__contains__)
    _s, words = generate._map_endpoint_doc([_segment(" so dev", " so", " dev"), _segment("oured you", "oured", " you")], [])
    # The second segment starts at 0 here, inside the first, which counts as no pause.
    assert [w["text"] for w in words] == [" so", " devoured", " you"]


def test_a_stored_transcript_is_joined_when_it_is_read(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("dubtitlerr.glossary.glossary.is_ordinary_word", WORDS.__contains__)
    stem = str(tmp_path / "Show - S01E01")
    doc = {"transcribe_version": common.TRANSCRIBE_VERSION, "words": _w((" make", 0), (" me", 0), (" m", 0), ("isa", 0))}
    artifact_store.put_json(stem, "words", doc)
    assert [w["text"] for w in common.read_words(stem)["words"]] == [" make", " me", " misa"]
    assert artifact_store.get_json(stem, "words") == doc  # the stored transcript itself is not rewritten
