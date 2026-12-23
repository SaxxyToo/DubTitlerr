"""#650: where a subtitle ends, learned from official dub captions."""

import json

import pytest

from dubtitlerr.core.data_lists import DATA_DIR
from dubtitlerr.pipeline import breaks, presentation, reflow


def _run(*parts):
    """Cards for ``parts``: text, then the pause after it. Words are 0.3 s long."""
    cards, words, t = [], [], 10.0
    for text, pause in parts:
        start = t
        for w in text.split():
            words.append({"text": w, "start": t, "end": t + 0.3, "prob": 0.9, "seg": 0})
            t += 0.3
        cards.append({"start": start, "end": t, "text": text})
        t += pause
    return cards, words


def _texts(cards, words):
    out, _ = presentation.restructure(cards, words)
    return [presentation.flatten(c["text"]) for c in out]


def test_a_single_word_shares_the_card_of_the_short_line_after_it():
    assert _texts(*_run(("Wait.", 0.2), ("I am coming with you.", 0))) == ["Wait. I am coming with you."]


def test_a_real_pause_keeps_two_sentences_apart():
    assert _texts(*_run(("Wait.", 1.5), ("I am coming with you.", 0))) == ["Wait.", "I am coming with you."]


def test_a_long_sentence_is_cut_at_its_comma_although_it_fits_one_card():
    text = "We tracked her up to the castle's tower, but we found nothing there at all."
    assert len(text) <= reflow.MAX_CHARS
    cards, words = _run((text, 0))
    for w in words[8:]:  # a breath after the comma
        w["start"], w["end"] = w["start"] + 0.3, w["end"] + 0.3
    assert _texts(cards, words) == ["We tracked her up to the castle's tower,", "but we found nothing there at all."]


def test_a_card_never_stops_after_a_little_word_that_belongs_to_the_next():
    text = "I have been looking for the man who took the sword from my father when he was still a young boy in the village"
    for card in _texts(*_run((text, 0)))[:-1]:
        assert card.split()[-1] not in {"the", "my", "a", "in", "from", "for"}


def test_slow_speech_leaves_no_one_word_scraps():
    cards, words = _run(("Please come on over here now.", 0))
    for k, w in enumerate(words):
        w["start"], w["end"] = 10 + k * 1.2, 10.3 + k * 1.2
    assert all(len(t.split()) > breaks.STUB_WORDS or t.endswith(".") for t in _texts(cards, words))


def test_every_card_respects_the_limits():
    cards, words = _run(("you see " * 60 + "it.", 0))
    for t in _texts(cards, words):
        assert len(t) <= reflow.MAX_CHARS and presentation._wrappable(t)


def test_two_speakers_never_share_a_card_that_cannot_show_two_dashes():
    long = "You are not going anywhere before you tell me all of it."
    cards, words = _run((long, 0), ("No.", 0))
    words[len(long.split())]["turn"] = True
    assert _texts(cards, words) == [long, "No."]


def test_the_period_of_a_title_does_not_end_a_sentence():
    assert breaks.ends_sentence('there."') and breaks.ends_sentence("what?")
    assert not breaks.ends_sentence("Mr.") and not breaks.ends_sentence("there,")


def test_words_that_a_repair_added_get_a_time_between_their_neighbours():
    _, words = _run(("I saw Kojiro there.", 0))
    card = {"text": "I saw old man Kojiro there.", "speech_start": 10.0, "speech_end": 11.2}
    timed = presentation._timed_tokens(card, (0, 3), words)
    assert [t["text"] for t in timed] == card["text"].split()
    assert [t["start"] for t in timed] == sorted(t["start"] for t in timed)
    assert timed[-1]["end"] == words[-1]["end"]


def test_the_weights_know_every_fact_the_code_states():
    """A fact without a weight counts for nothing, and a weight without a fact is dead: fit again after a change."""
    w = breaks.weights()
    stated = {"always"}
    for before in ("end.", "end!", "end?", "end…", "well,", "word", "word:"):
        stated |= breaks.facts(before, "next", 0.1, 5, 5, 1, 1).keys()
    assert stated == set(w)


@pytest.mark.parametrize("content", [None, "{}", "not json"])
def test_a_broken_weights_file_stops_with_its_name(content, tmp_path, monkeypatch):
    if content is not None:
        (tmp_path / breaks.WEIGHTS_FILE).write_text(content)
    monkeypatch.setattr(breaks, "DATA_DIR", tmp_path)
    breaks.weights.cache_clear()
    try:
        with pytest.raises(RuntimeError, match=breaks.WEIGHTS_FILE):
            breaks.weights()
    finally:
        breaks.weights.cache_clear()


def test_the_weights_file_holds_no_show_names():
    doc = json.loads((DATA_DIR / breaks.WEIGHTS_FILE).read_text())
    assert set(doc) == {"about", "shows", "places", "right_on_new_shows", "weights"}
