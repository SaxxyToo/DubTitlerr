"""The term registry: kinds, forms, status, and the dedup every consumer now shares.

The contract these tests pin, in one sentence: a glossary file that carries no registry keys must
behave EXACTLY as it did before (same strings reachable, same order), and a file that carries them
must be able to demonstrate which terms are in service, which are coverage, and what each one is.
"""

from __future__ import annotations

import json

import pytest

from dubtitlerr.glossary import glossary, terms


def _union(cfg):
    """Every string a consumer could see in a v2 file: names, phrases and hard_fixes values."""
    return (
        {s.casefold() for s in (cfg.get("names") or [])}
        | {s.casefold() for s in (cfg.get("phrases") or [])}
        | {str(v).casefold() for v in (cfg.get("hard_fixes") or {}).values()}
    )


# --- fold ---------------------------------------------------------------------------------


def test_fold_collapses_whitespace_and_case():
    assert terms.fold("  Asuka   Langley SORYU ") == "asuka langley soryu"
    assert terms.fold("") == ""
    assert terms.fold(None) == ""


# --- classify: conservative by design ------------------------------------------------------


@pytest.mark.parametrize(
    "term, kind",
    [
        ("Sensei", "honorific"),
        ("Senpai", "honorific"),
        ("Captain", "honorific"),
        ("NERV", "org"),
        ("SEELE", "org"),
        ("LCL", "org"),
        ("Tokyo City", "place"),
        ("Hidden Leaf Village", "place"),
        ("Marine Corps", "org"),
        ("Domain Expansion", "technique"),
        ("Water Breathing", "technique"),
    ],
)
def test_classify_reads_the_shapes_it_can_prove(term, kind):
    assert terms.classify(term) == kind


@pytest.mark.parametrize("term", ["EVA-01", "Tokyo-3", "Asuka Langley Soryu", "Zoro", "Prog Knife", "AT Field"])
def test_classify_refuses_to_guess(term):
    """A numbered designation is a machine OR a place; a bare name has no proof either way. The
    registry records `unknown` rather than putting a place in a prompt's Things group."""
    assert terms.classify(term) == "unknown"


def test_classify_honours_a_recorded_kind_over_the_heuristic():
    assert terms.classify("Tokyo-3", recorded="place") == "place"
    assert terms.classify("NERV", recorded="bogus") == "org"  # an unknown label is not recorded


# --- normalize: dedup that never loses a string --------------------------------------------


def test_a_v2_glossary_keeps_every_string_and_its_order():
    cfg = {"names": ["Zoro", "Nami", "Sanji"], "phrases": ["Grand Line"], "hard_fixes": {"zolo": "Zoro"}}
    reg = terms.normalize(cfg)
    assert reg["names"] == ["Zoro", "Nami", "Sanji"]
    assert reg["phrases"] == ["Grand Line"]
    assert _union(reg) == _union(cfg)


def test_duplicate_names_collapse_case_insensitively_keeping_the_first_spelling():
    reg = terms.normalize({"names": ["Jujutsu", "jujutsu", "JUJUTSU"]})
    assert reg["names"] == ["Jujutsu"]


def test_a_name_that_is_already_a_phrase_is_dropped_from_names():
    """It stays reachable through `phrases`, which is where the multi-word tier reads it."""
    cfg = {"names": ["AT Field", "Shinji"], "phrases": ["AT Field"]}
    reg = terms.normalize(cfg)
    assert reg["names"] == ["Shinji"]
    assert reg["phrases"] == ["AT Field"]
    assert _union(reg) == _union(cfg)


def test_a_multiword_name_moves_to_phrases_because_the_token_tier_can_never_match_it():
    cfg = {"names": ["Pen Pen", "Asuka"], "phrases": []}
    reg = terms.normalize(cfg)
    assert reg["names"] == ["Asuka"]
    assert reg["phrases"] == ["Pen Pen"]
    assert reg["promoted_to_phrases"] == 1
    assert _union(reg) == _union(cfg)


def test_an_honorific_kind_keeps_a_common_noun_out_of_the_corrector():
    """Jujutsu Kaisen's live glossary carries `senpai -> Sensei`. Recorded as an honorific, the term
    stops being a correction target -- a common noun is ordinary speech."""
    cfg = {"names": ["Senpai", "Itadori"], "kinds": {"senpai": "honorific"}}
    reg = terms.normalize(cfg)
    assert reg["names"] == ["Itadori"]
    assert not terms.is_correctable("Senpai", reg["kinds"])
    assert terms.is_correctable("Itadori", reg["kinds"])


def test_an_inferred_kind_does_not_change_behaviour():
    """Inference is reported, never acted on: upgrading must not silently rewrite a show."""
    cfg = {"names": ["NERV", "Captain"]}
    reg = terms.normalize(cfg)
    assert reg["kinds"] == {}  # nothing recorded
    assert reg["inferred"]["nerv"] == "org"
    assert "Captain" in reg["names"]  # honorific inferred, but still correctable


def test_status_defaults_every_live_term_to_in_service_and_every_other_to_its_recorded_one():
    cfg = {"names": ["Zoro"], "phrases": ["Grand Line"], "verified": ["Vivre Card", "Zoro"], "known": ["sushi"]}
    reg = terms.normalize(cfg)
    assert reg["status"]["zoro"] == "in_service"
    assert reg["status"]["grand line"] == "in_service"


def test_coverage_separates_in_service_from_verified_coverage():
    cfg = {"names": ["Zoro"], "verified": ["Zoro", "Vivre Card", "Binks Sake"]}
    cov = terms.coverage(cfg)
    assert cov["in_service"] == 1
    assert cov["verified"] == 3
    assert cov["verified_not_in_service"] == 2


def test_forms_for_always_includes_the_canonical_first():
    forms = {"asuka langley soryu": ["Asuka", "Soryu"]}
    assert terms.forms_for(forms, "Asuka Langley Soryu") == ["Asuka Langley Soryu", "Asuka", "Soryu"]
    assert terms.forms_for({}, "Zoro") == ["Zoro"]


# --- load_dict: the one normalization point every consumer shares ---------------------------


def test_load_dict_exposes_the_registry_and_dedups_the_lists():
    g = glossary.load_dict(
        {"names": ["Zoro", "zoro", "Asuka Langley"], "phrases": ["Asuka Langley"], "kinds": {"asuka langley": "person"}}
    )
    assert g["names"] == ["Zoro"]
    assert g["phrases"] == ["Asuka Langley"]
    assert g["kinds"] == {"asuka langley": "person"}
    assert g["status"]["zoro"] == "in_service"
    assert g["terms"]["zoro"]["kind"] == "unknown"


def test_load_dict_still_splits_fixes_by_shape():
    g = glossary.load_dict({"hard_fixes": {"zolo": "Zoro", "grand line": "Grand Line"}})
    assert g["token_fixes"] == {"zolo": "Zoro"}
    assert g["phrase_fixes"] == {"grand line": "Grand Line"}


def test_load_dict_drops_every_key_it_does_not_name():
    """The registry is additive: an unknown key must still never reach a consumer."""
    g = glossary.load_dict({"names": ["Zoro"], "review_rulings": {"x": {}}, "schema": 3})
    assert "review_rulings" not in g
    assert "schema" not in g


# --- migrate: additive, idempotent, lossless -----------------------------------------------


def test_migrate_is_additive_and_keeps_every_string():
    cfg = {
        "show": "One Piece",
        "names": ["Zoro", "Pen Pen"],
        "phrases": ["Grand Line"],
        "hard_fixes": {"zolo": "Zoro", "shinji": "Shinji"},
        "verified": ["Zoro", "Vivre Card"],
        "known": ["sushi"],
        "flagged": {"Binks Sake": {"reason": "song"}},
    }
    out, rep = terms.migrate(cfg)
    assert out["show"] == "One Piece"
    assert _union(out) == _union(cfg)
    assert out["schema"] == 3
    assert out["kinds"]["zoro"] == "unknown"
    assert out["status"]["vivre card"] == "verified_not_seen"
    assert out["status"]["binks sake"] == "flagged"
    assert out["status"]["zoro"] == "in_service"
    assert rep["promoted_to_phrases"] == 1


def test_migrate_records_a_case_only_fix_as_a_form_and_leaves_the_fix_in_place():
    out, _ = terms.migrate({"names": ["Shinji"], "hard_fixes": {"shinji": "Shinji"}})
    assert out["hard_fixes"] == {"shinji": "Shinji"}  # the fix still works
    assert "Shinji" in out["forms"]["shinji"]


def test_migrate_is_idempotent():
    once, _ = terms.migrate({"names": ["Zoro", "Pen Pen"], "phrases": [], "verified": ["Vivre Card"]})
    twice, _ = terms.migrate(once)
    assert once == twice


def test_migrate_does_not_mutate_its_input():
    cfg = {"names": ["Pen Pen"], "phrases": []}
    terms.migrate(cfg)
    assert cfg == {"names": ["Pen Pen"], "phrases": []}


# --- the report tool ----------------------------------------------------------------------


def test_tool_reports_the_two_numbers_that_were_missing(tmp_path, capsys):
    from tools import glossary_schema

    (tmp_path / "Show.json").write_text(
        json.dumps({"show": "Show", "names": ["Zoro", "zoro", "Pen Pen"], "verified": ["Zoro", "Vivre Card"]}),
        encoding="utf-8",
    )
    assert glossary_schema.main([str(tmp_path), "--json"]) == 0
    row = json.loads(capsys.readouterr().out)[0]
    assert row["duplicate_names"] == 1
    assert row["verified_not_in_service"] == 1
    assert row["promoted_to_phrases"] == 1


def test_tool_dry_run_writes_nothing(tmp_path, capsys):
    from tools import glossary_schema

    path = tmp_path / "Show.json"
    before = json.dumps({"show": "Show", "names": ["Pen Pen"], "phrases": []})
    path.write_text(before, encoding="utf-8")
    assert glossary_schema.main([str(tmp_path), "--migrate"]) == 0
    assert path.read_text(encoding="utf-8") == before
    assert "would write" in capsys.readouterr().out


def test_tool_write_is_reversible_from_the_diff(tmp_path, capsys):
    from tools import glossary_schema

    path = tmp_path / "Show.json"
    path.write_text(json.dumps({"show": "Show", "names": ["Zoro"], "verified": ["Vivre Card"]}), encoding="utf-8")
    assert glossary_schema.main([str(tmp_path), "--migrate", "--write"]) == 0
    out = json.loads(path.read_text(encoding="utf-8"))
    assert out["schema"] == 3
    assert out["status"]["vivre card"] == "verified_not_seen"
    assert out["names"] == ["Zoro"]  # the pipeline's view is unchanged
