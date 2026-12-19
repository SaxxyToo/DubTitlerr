"""Second-opinion ASR as repair evidence: aligned alternatives, the prompt block, alt_unattested."""

from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import asr_agreement as aa
from dubtitlerr.pipeline.guards import chain
from dubtitlerr.pipeline.repair_prompt import build_prompt

CARDS = ["Hey, wait for me!", "The gate closes at noon.", "Run!"]


def test_alternatives_keep_the_other_decoders_wording():
    other = ["Hey,", "wait", "for", "me!", "The", "gate", "closes", "at", "nine.", "Run!"]
    assert aa.card_alternatives(CARDS, other) == ["", "The gate closes at nine.", ""]


def test_alternative_sets_dedupe_by_tokens():
    a = ["hey", "wait", "for", "me", "the", "gate", "closes", "at", "nine", "run"]
    b = ["Hey", "wait", "for", "me.", "The", "gate", "closes", "at", "nine!", "Run"]
    sets = aa.card_alternative_sets(CARDS, [a, b])
    assert sets[0] == [] and sets[2] == [] and len(sets[1]) == 1


def test_prompt_carries_alternatives_before_the_asr_line_only_when_given():
    gl = glossary.load_dict({})
    p = build_prompt("the gate closes at moon", "", gl, alts=["The gate closes at noon."])
    assert "<other_asr_pass>The gate closes at noon.</other_asr_pass>" in p
    assert p.index("<other_asr_pass>") < p.rindex("ASR line:")
    assert p.rstrip().endswith("Corrected line:")
    assert "other_asr_pass" not in build_prompt("the gate closes at moon", "", gl)


def test_alt_unattested_requires_added_words_from_some_pass():
    alts = ["The gate closes at noon.", "the gate closed at noon"]
    assert not chain.alt_unattested("the gate closes at moon", "The gate closes at noon.", alts)
    assert chain.alt_unattested("the gate closes at moon", "The gate opens at noon.", alts)
    assert not chain.alt_unattested("the gate closes at at moon", "the gate closes at moon", alts)  # deletion only


def test_rejecting_guard_applies_alt_check_only_without_a_reference():
    gl = glossary.load_dict({})
    orig, new = "the gate closes at moon.", "The gate opens at noon."
    alts = ["The gate closes at noon."]
    assert chain.rejecting_guard(orig, new, "", 4.0, gl, alts=alts) == "alt_unattested"
    assert chain.rejecting_guard(orig, new, "", 4.0, gl) != "alt_unattested"
    assert chain.rejecting_guard(orig, new, "The gate opens at noon.", 4.0, gl, alts=alts) != "alt_unattested"
    assert chain.accept_repair(orig, "The gate closes at noon.", "", 4.0, gl, alts=alts)
