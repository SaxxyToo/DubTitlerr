"""#650: a single word shares the card of the line after it."""

import pytest

from dubtitlerr.pipeline import presentation


def _run(first, second, gap):
    cards, words, t = [], [], 10.0
    for text in (first, second):
        start = t
        for w in text.split():
            words.append({"text": w, "start": t, "end": t + 0.3, "prob": 0.9, "seg": 0})
            t += 0.3
        cards.append({"start": start, "end": t, "text": text})
        t += gap
    out, _ = presentation.restructure(cards, words)
    return [c["text"].replace("\n", " ") for c in out]


def test_a_single_word_joins_the_line_after_it():
    assert _run("Wait.", "I am coming with you.", 0.4) == ["Wait. I am coming with you."]


@pytest.mark.parametrize(
    ("first", "second", "gap"),
    [
        ("Wait.", "I am coming with you.", 0.6),  # a real pause
        ("Ready?", "I was born ready.", 0.4),  # probably somebody else's answer
        ('"Ready?"', "I was born ready.", 0.4),
        ("I am coming with you.", "Wait.", 0.4),  # the word comes last
        ("Come on.", "I am coming with you.", 0.4),  # two words
        ("Wait.", "I am " + "really " * 10 + "sorry.", 0.4),  # more than a card holds
    ],
)
def test_these_stay_two_cards(first, second, gap):
    assert len(_run(first, second, gap)) == 2


def test_the_last_word_of_a_longer_sentence_does_not_pull_in_the_next_one():
    texts = ["I will be waiting for you over", "there.", "I am coming."]
    cards, words, t = [], [], 10.0
    for text, gap in zip(texts, (0.05, 0.4, 0)):
        start = t
        for w in text.split():
            words.append({"text": w, "start": t, "end": t + 0.3, "prob": 0.9, "seg": 0})
            t += 0.3
        cards.append({"start": start, "end": t, "text": text})
        t += gap
    out, _ = presentation.restructure(cards, words)
    assert [c["text"].replace("\n", " ") for c in out] == ["I will be waiting for you over there.", "I am coming."]


def test_a_known_change_of_speaker_never_ends_up_undashed():
    cards = [{"start": 10.0, "end": 10.3, "text": "Wait."}, {"start": 10.6, "end": 11.8, "text": "Why should I?"}]
    words = [{"text": "Wait.", "start": 10.0, "end": 10.3, "prob": 0.9, "seg": 0}]
    for i, w in enumerate("Why should I?".split()):
        words.append({"text": w, "start": 10.6 + 0.4 * i, "end": 11.0 + 0.4 * i, "prob": 0.9, "seg": 0})
    words[1]["turn"] = True
    out, _ = presentation.restructure(cards, words)
    assert len(out) == 2 or all(line.startswith("- ") for line in out[0]["text"].split("\n"))
