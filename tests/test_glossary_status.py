"""A buried term stops reaching the corrector -- and a merely flagged one does NOT.

The distinction is the whole safety argument of this file:

* `status: flagged` / `status: retired` is a VERDICT (a migration ran, a human decided). The term
  leaves `names`, `phrases` and the fix map, even though the stale list entry still exists.
* a bare `flagged` entry is review WORK, not a verdict. Measured on the 80 glossaries on hand, 25
  carry flagged entries that are still live names, so reading that
  queue as a bury signal would stop correcting real characters across half the library on an
  upgrade nobody approved.
"""

from __future__ import annotations

from dubtitlerr.glossary import glossary, terms


def test_a_flagged_status_keeps_the_term_out_of_every_view():
    cfg = {
        "names": ["Alice", "Bob"],
        "status": {"bob": "flagged"},
        "hard_fixes": {"bobb": "Bob"},
    }
    g = glossary.load_dict(cfg)
    assert g["names"] == ["Alice"]
    assert "bobb" not in g["token_fixes"]  # the fix would resurrect the buried canonical
    assert g["excluded"] == ["bob"]


def test_a_retired_status_buries_a_phrase_too():
    cfg = {"phrases": ["Binks Sake", "North Sea"], "status": {"binks sake": "retired"}}
    assert terms.normalize(cfg)["phrases"] == ["North Sea"]


def test_a_proposed_term_is_still_correctable():
    """`proposed` is what mining produces: seen, not adjudicated. Hiding it would undo mining."""
    cfg = {"names": ["Alice", "Bob"], "status": {"bob": "proposed"}}
    assert glossary.load_dict(cfg)["names"] == ["Alice", "Bob"]


def test_a_flagged_entry_without_a_status_keeps_the_term_correctable():
    """The safety property. 25 of 80 glossaries carry this shape; none of them may change."""
    cfg = {"names": ["Alice", "Bob"], "flagged": {"alice": {"reason": "near-miss"}}}
    g = glossary.load_dict(cfg)
    assert g["names"] == ["Alice", "Bob"]
    assert g["excluded"] == []


def test_burying_a_canonical_drops_a_fix_that_pointed_at_it():
    cfg = {
        "names": ["Alice"],
        "hard_fixes": {"alisa": "Alice", "roronoa": "Alice", "bobb": "Bob"},
        "status": {"alice": "retired"},
    }
    g = glossary.load_dict(cfg)
    assert g["token_fixes"] == {"bobb": "Bob"}  # the unrelated fix survives; both Alice fixes go
    assert g["names"] == []


def test_the_repair_list_loses_a_buried_term():
    """`_glossary_terms` reads names+phrases+fix values off load_dict, so the LLM stops being told
    to verify a retired spelling."""
    from dubtitlerr.pipeline.repair_prompt import _glossary_terms

    cfg = {"names": ["Alice", "Bob"], "phrases": ["North Sea"], "status": {"bob": "flagged"}}
    listed = _glossary_terms(glossary.load_dict(cfg))
    assert "Bob" not in listed
    assert "Alice" in listed and "North Sea" in listed


def test_coverage_reports_what_the_runtime_dropped():
    cfg = {"names": ["Alice", "Bob", "Erin"], "status": {"bob": "flagged", "erin": "retired"}}
    cov = terms.coverage(cfg)
    assert cov["excluded_from_runtime"] == 2
    assert cov["in_service"] == 1


def test_a_v3_file_with_no_status_is_untouched():
    cfg = {"names": ["Alice"], "phrases": ["North Sea"], "hard_fixes": {"alisa": "Alice"}}
    g = glossary.load_dict(cfg)
    assert g["names"] == ["Alice"]
    assert g["phrases"] == ["North Sea"]
    assert g["token_fixes"] == {"alisa": "Alice"}
    assert g["excluded"] == []
