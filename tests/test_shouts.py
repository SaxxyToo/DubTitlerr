"""A clearly heard shout ("No! No! No!") is dialogue; a decoder loop is not."""

from dubtitlerr.pipeline import hallucination as h


def _said(text, start, end):
    return {"text": text, "start": start, "end": end, "source_start": start, "source_end": end, "avg_logprob": -0.2}


def test_a_clearly_heard_shout_is_kept_and_a_doubtful_one_is_not():
    shout = _said("No! No! No! No! No! No!", 10.0, 12.5)
    assert h.drop_reason(shout, clear=h.heard_clearly(shout, [0.8] * 6)) is None
    assert h.drop_reason(shout, clear=h.heard_clearly(shout, [0.1] * 6)) == "repetition"
    assert h.drop_reason(shout, clear=h.heard_clearly(shout, [])) == "repetition", "no evidence is not a shout"


def test_words_faster_than_speech_are_a_loop_however_sure_the_decoder_was():
    loop = _said("Go go go go go go go go go go", 10.0, 11.0)
    assert not h.heard_clearly(loop, [0.95] * 10)


def test_clearly_heard_cards_of_one_word_become_one_card_instead_of_none():
    cards = [_said("Whoa!", i * 1.0, i * 1.0 + 0.8) for i in range(6)]
    assert h.repeat_loops(cards, clear=[False] * 6)[0] == set(range(6))
    assert h.repeat_loops(cards, clear=[True] * 5 + [False]) == (set(), {})
    assert [c["text"] for c in h.collapse_runs(cards)] == ["Whoa!"]
