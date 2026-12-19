from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import asr_agreement as AA
from dubtitlerr.pipeline import generate


def test_vote_needs_every_other_pass_to_agree():
    cards = ["we should go now", "the cat sat down"]
    a = "we should go now the bat sat down".split()
    b = "we should go now the bat sat down".split()
    assert AA.card_votes(cards, [a, b]) == ["", "the bat sat down"]


def test_no_vote_when_the_other_passes_disagree_with_each_other():
    cards = ["the cat sat down"]
    assert AA.card_votes(cards, ["the bat sat down".split(), "the hat sat down".split()]) == [""]


def test_one_other_pass_is_not_a_vote():
    assert AA.card_votes(["the cat sat down"], ["the bat sat down".split()]) == [""]


def test_casing_and_fillers_alone_do_not_outvote():
    assert AA.card_votes(["Okay, the cat sat."], ["ok the cat um sat".split(), "okay the cat sat".split()]) == [""]


def test_apply_votes_replaces_text_drops_word_probs_and_marks_card():
    cards = [{"text": "the cat sat down", "word_probs": [0.9, 0.2, 0.9, 0.9]}, {"text": "and left", "word_probs": [0.9, 0.9]}]
    others = ["the bat sat down and left".split()] * 2
    n = generate.apply_votes(cards, others, glossary.load_dict({}))
    assert n == 1
    assert cards[0]["text"] == "the bat sat down" and cards[0]["asr_voted"] and "word_probs" not in cards[0]
    assert cards[1] == {"text": "and left", "word_probs": [0.9, 0.9]}
