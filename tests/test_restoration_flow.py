"""#570: the tidy-up never ends, or restarts, a sentence that runs on across cards."""

import pytest

from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import restoration


@pytest.fixture(autouse=True)
def ordinary(monkeypatch):
    monkeypatch.setattr(glossary, "is_ordinary_word", lambda w: w.lower() in {"for", "then", "we", "and"})


def cards(*texts):
    return [{"start": float(i), "end": i + 1.0, "text": t} for i, t in enumerate(texts)]


def tidy(texts, reply):
    out, report = restoration.restore_cards(cards(*texts), ask=lambda prompt, n: reply)
    assert report["words_preserved"]
    return [c["text"] for c in out]


@pytest.mark.parametrize("mark", [".", "…", "?", "!"])
def test_a_card_whose_sentence_goes_on_gets_no_end_mark(mark):
    texts = ["we waited by the old bridge all night", "for hours."]
    got = tidy(texts, f"[0] We waited by the old bridge all night{mark}\n[1] For hours.")
    assert got == ["We waited by the old bridge all night", "for hours."]


def test_a_finished_sentence_still_gets_its_mark():
    got = tidy(["we waited by the old bridge all night", "Then we left."], "[0] We waited by the old bridge all night.")
    assert got[0].endswith("night.")


def test_a_mark_the_card_already_had_stays():
    before = cards("We waited.", "for hours.")
    assert restoration.keep_flow(before, before, 0, "We waited…") == "We waited…"


@pytest.mark.parametrize(
    ("start", "candidate", "want"),
    [
        ("for hours.", "For hours.", "for hours."),
        ("kira went.", "Kira went.", "Kira went."),  # a name keeps its capital
        ("i went.", "I went.", "I went."),
        ("i'll go.", "I'll go.", "I'll go."),
    ],
)
def test_a_card_in_the_middle_of_a_sentence_keeps_its_lowercase(start, candidate, want):
    before = cards("We waited", start)
    assert restoration.keep_flow(before, before, 1, candidate) == want


def test_a_capital_at_a_real_start_is_kept():
    before = cards("We waited.", "for hours.")
    assert restoration.keep_flow(before, before, 1, "For hours.") == "For hours."
