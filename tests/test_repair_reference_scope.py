"""REPAIR_REF_SCOPE: the reference is only shown where it can be evidence about a name."""

from dubtitlerr.pipeline.repair_reference import name_suspect, ref_for_prompt, ref_scope

GLOSS = {"names": ["Denji", "Makima", "Meowy", "Pochita", "Tendou", "Hayakawa"]}
REF = "Good work, Denji. This one's corpse will fetch a hefty sum on the black market."


def test_scope_is_off_by_default(monkeypatch):
    monkeypatch.delenv("REPAIR_REF_SCOPE", raising=False)
    assert ref_scope() is False
    assert ref_for_prompt("ah excellent work denji someone on the black market", REF, GLOSS) == REF


def test_scope_reads_the_env_per_call(monkeypatch):
    monkeypatch.setenv("REPAIR_REF_SCOPE", "1")
    assert ref_scope() is True
    monkeypatch.setenv("REPAIR_REF_SCOPE", "0")
    assert ref_scope() is False


def test_near_miss_of_a_glossary_name_is_suspect(monkeypatch):
    monkeypatch.setenv("REPAIR_REF_SCOPE", "1")
    for text in ("If you happen to be one of them, Pojita,", "Since Meowie is safe,", "Thanks for the heads up , Tendo."):
        assert name_suspect(text, GLOSS), text
        assert ref_for_prompt(text, REF, GLOSS) == REF, text


def test_ordinary_line_gets_no_reference(monkeypatch):
    monkeypatch.setenv("REPAIR_REF_SCOPE", "1")
    text = "ah excellent work denji someone on the black market"
    assert name_suspect(text, GLOSS) is False
    assert ref_for_prompt(text, REF, GLOSS) == ""


def test_lowercase_and_short_tokens_are_not_names():
    assert name_suspect("denji", GLOSS) is False  # lowercase: ordinary word in ASR text
    assert name_suspect("me", GLOSS) is False
    assert name_suspect("", GLOSS) is False


def test_correctly_spelled_name_still_gets_the_reference(monkeypatch):
    monkeypatch.setenv("REPAIR_REF_SCOPE", "1")
    # A name already spelled right is still corroborated by the reference.
    assert name_suspect("Denji is here.", GLOSS) is True


def test_empty_reference_stays_empty(monkeypatch):
    monkeypatch.setenv("REPAIR_REF_SCOPE", "1")
    assert ref_for_prompt("Pojita", "", GLOSS) == ""
    assert ref_for_prompt("Pojita", None, GLOSS) == ""


def test_glossary_without_names_never_flags(monkeypatch):
    monkeypatch.setenv("REPAIR_REF_SCOPE", "1")
    assert name_suspect("Pojita", {"names": []}) is False
    assert ref_for_prompt("Pojita", REF, {"names": []}) == ""
