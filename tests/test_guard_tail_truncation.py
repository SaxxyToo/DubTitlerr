"""A card that stops mid-sentence must not lose the words that continue onto the next card."""

from dubtitlerr.pipeline.guards import chain


def test_trailing_fragment_is_not_truncated():
    assert chain.truncates_tail("He died. I", "He died.") is True
    assert chain.truncates_tail("You're right. That", "You're right.") is True
    assert chain.truncates_tail("ah excellent work denji someone on the black market", "Ah, excellent work, Denji. Someone")


def test_a_replaced_final_word_is_a_repair_not_a_truncation():
    assert chain.truncates_tail("get in lines", "Get in line.") is False
    assert chain.truncates_tail("If you happen to be one of them, Pojita,", "If you happen to be one of them, Pochita,") is False


def test_a_finished_sentence_has_no_tail_to_protect():
    assert chain.truncates_tail("We go now.", "We go.") is False
    assert chain.truncates_tail("Go now!", "Go.") is False


def test_additions_and_rewrites_are_not_truncations():
    assert chain.truncates_tail("apprentice.", "My apprentice.") is False
    assert chain.truncates_tail("He strike with your blade.", "He strikes with your blade.") is False
    assert chain.truncates_tail("", "x") is False
    assert chain.truncates_tail("hello there", "") is False


def test_the_gate_records_the_refusal():
    gloss = {"names": [], "phrases": [], "token_fixes": {}, "phrase_fixes": {}, "show": "x"}
    name = chain.rejecting_guard("He died. I", "He died.", "", 2.0, gloss)
    assert name == "tail_truncated"
