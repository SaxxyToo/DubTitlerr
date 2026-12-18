"""repair_candidates: which words are in doubt and which spellings are offered for them."""

import pytest

from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import repair_candidates as rc


@pytest.fixture(autouse=True)
def word_list(monkeypatch, tmp_path):
    """A small English list so is_english() does not depend on the host dictionary (CI has none)."""
    wl = tmp_path / "words"
    wl.write_text("hello\nthere\nsaw\nyesterday\ni\nwait\nto\ntold\nfor\nwe\nneed\nget\nthe\nboat\ndark\ngo\nsay\nit\n")
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(wl))
    monkeypatch.setattr(glossary, "_WORDS", None)


def _gloss(**over):
    cfg = {"show": "Test Show", "names": ["Zoro", "Nami", "Sorrow"], "phrases": [], "hard_fixes": {}}
    cfg.update(over)
    return glossary.load_dict(cfg)


def test_a_misspelled_name_is_marked_with_its_glossary_candidates():
    out = rc.marked_words("i told Zorro to wait for Nami", _gloss(), "I told Zoro to wait for Nami.")
    assert [w["id"] for w in out] == ["w1"]
    w = out[0]
    assert w["text"] == "Zorro" and (w["start"], w["end"]) == (7, 12)
    c = [x["text"] for x in w["candidates"]]
    assert c[0] == "Zoro"  # best similarity first
    assert "Zorro" not in c  # never its own candidate
    assert [x["id"] for x in w["candidates"]] == [f"c{i + 1}" for i in range(len(w["candidates"]))]


def test_a_glossary_spelling_is_not_marked():
    out = rc.marked_words("I told Zoro to wait for Nami", _gloss(), "")
    assert out == []


def test_the_span_excludes_punctuation_around_the_word():
    out = rc.marked_words("Zorro, wait!", _gloss(), "")
    assert out[0]["text"] == "Zorro" and out[0]["start"] == 0 and out[0]["end"] == 5


def test_a_low_word_probability_marks_an_english_word():
    # "hello" is an English word and not a glossary name -- only the probability can mark it.
    out = rc.marked_words("hello there", _gloss(), "", word_probs=[0.1, 0.99])
    assert [w["text"] for w in out] == ["hello"]


def test_misaligned_word_probs_are_ignored():
    """word_probs is a time-window join and may not line up with the tokens; a wrong-length list
    must not leak a probability onto the wrong word."""
    out = rc.marked_words("hello there Zoro", _gloss(), "", word_probs=[0.99])
    assert out == []


def test_a_capitalised_word_mid_sentence_is_marked_but_not_the_first_word():
    out = rc.marked_words("I saw Hello yesterday", _gloss(), "")
    assert [w["text"] for w in out] == ["Hello"]
    # a capitalised first word is ordinary sentence case and is not marked for that reason
    assert rc.marked_words("Hello saw it", _gloss(), "") == []
    # a glossary spelling is a known name, not an unknown capital
    assert rc.marked_words("I saw Zoro yesterday", _gloss(), "") == []


def test_candidates_come_from_the_reference_too():
    out = rc.marked_words("i told Gol to go", _gloss(), "I told Goll there to go.")
    c = [x["text"] for x in out[0]["candidates"]]
    assert "Goll" in c


def test_candidates_are_capped_and_deduplicated():
    names = [f"Zor{i}" for i in range(12)]
    out = rc.marked_words("Zorro!", glossary.load_dict({"names": names}), "")
    assert len(out[0]["candidates"]) == rc.MAX_CANDIDATES
    low = [c["text"].lower() for c in out[0]["candidates"]]
    assert len(low) == len(set(low))


def test_at_most_three_words_are_marked_per_line():
    out = rc.marked_words("Zorro Nami Kroko Gol Danga", _gloss(), "")
    assert len(out) == rc.MAX_MARKED
    assert [w["id"] for w in out] == ["w1", "w2", "w3"]


def test_ordered_terms_episode_then_arc_then_rest():
    g = glossary.load_dict(
        {
            "names": ["A", "B", "C", "D"],
            "arc_tags": {"b": ["arc1"], "c": ["arc2"]},
            "episode_tags": {"d": ["s01e01"]},
        }
    )
    assert rc.ordered_terms(g, arc="arc1", episode="s01e01") == ["D", "A", "B", "C"]
    assert rc.ordered_terms(g) == ["A", "B", "C", "D"]


def test_prompt_terms_and_candidates_share_one_order():
    from dubtitlerr.pipeline import repair_prompt

    g = glossary.load_dict({"names": ["Zoro", "Nami"], "arc_tags": {"nami": ["arc1"]}})
    assert repair_prompt._glossary_terms(g, arc="arc1") == "Zoro, Nami"
    assert rc.ordered_terms(g, arc="arc1") == ["Zoro", "Nami"]
