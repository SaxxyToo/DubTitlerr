"""dub_deletion / dub_unattested: with a dub-caption reference, only attested changes ship."""

from dubtitlerr.core import reftracks
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline.guards import chain

DUB = reftracks.ROLE_DUB
REF = "I told you to wait for me at the gate"


def test_attested_addition_passes():
    assert (
        chain.dub_strict_refusal("I told you to wait for me at the gale", "I told you to wait for me at the gate", REF, DUB)
        is None
    )


def test_unattested_addition_is_refused():
    assert chain.dub_strict_refusal("I told you to wait", "I told them to wait", REF, DUB) == "dub_unattested"


def test_pure_deletion_is_refused():
    assert chain.dub_strict_refusal("I told you you to wait", "I told you to wait", REF, DUB) is None  # same word set
    assert chain.dub_strict_refusal("I told you to wait here", "I told you to wait", REF, DUB) == "dub_deletion"


def test_punctuation_and_case_only_pass():
    assert chain.dub_strict_refusal("i told you to wait", "I told you to wait.", REF, DUB) is None


def test_other_roles_and_empty_window_untouched():
    assert chain.dub_strict_refusal("I told you to wait", "I told them to wait", REF, reftracks.ROLE_TRANSLATION) is None
    assert chain.dub_strict_refusal("I told you to wait", "I told them to wait", "", DUB) is None
    assert chain.dub_strict_refusal("I told you to wait", "I told them to wait", REF, None) is None


def test_switch_off(monkeypatch):
    monkeypatch.setenv("REPAIR_GATE_DUB_STRICT", "0")
    assert chain.dub_strict_refusal("I told you to wait here", "I told you to wait", REF, DUB) is None


def test_rejecting_guard_reports_label():
    assert (
        chain.rejecting_guard("I told you to wait here.", "I told you to wait.", REF, 4.0, glossary.load_dict({}), ref_role=DUB)
        == "dub_deletion"
    )
