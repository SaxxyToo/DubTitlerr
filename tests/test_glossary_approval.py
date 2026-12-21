"""#450: with GLOSSARY_APPROVAL on, nothing learned automatically changes a glossary.

Each lane that used to write on its own (acquire, verify, the review policy's tier 2, a prior
automatic apply ruling, the miner) leaves an ``awaiting-approval`` flag instead, and the expiry
sweep leaves name decisions in place. With the setting off every lane behaves as before.
"""

import json

import pytest

from dubtitlerr.core import queue_hygiene
from dubtitlerr.glossary import glossary
from dubtitlerr.glossary import glossary_acquire as ga
from dubtitlerr.glossary import glossary_verify as gv
from dubtitlerr.glossary import review_policy as rp

APPLY_PROPOSAL = {
    "variant": "Syrahose",
    "canonical": "Shirahoshi",
    "variant_count": 2,
    "canonical_count": 56,
    "score": 0.755,
    "verdict": "apply",
    "reason": "dominant",
    "bound": 0.883,
}


@pytest.fixture
def approving(monkeypatch):
    monkeypatch.setenv("GLOSSARY_APPROVAL", "1")


def base(**extra):
    g = {"show": "S", "names": [], "phrases": [], "hard_fixes": {}, "verified": []}
    g.update(extra)
    return g


@pytest.mark.parametrize(("value", "on"), [("1", True), ("true", True), ("ON", True), ("0", False), ("", False)])
def test_the_setting_is_read_as_a_boolean(monkeypatch, value, on):
    monkeypatch.setenv("GLOSSARY_APPROVAL", value)
    assert glossary.approval_required() is on


def test_acquire_flags_an_apply_verdict_instead_of_writing_a_fix(approving):
    g = ga.apply_proposals({"show": "S"}, [dict(APPLY_PROPOSAL)], run_id="run1")
    assert not (g.get("hard_fixes") or {})
    assert "Syrahose" not in (g.get("acquired") or {})
    assert g["flagged"]["Syrahose"]["reason"] == glossary.APPROVAL_REASON


def test_acquire_still_writes_with_the_setting_off(monkeypatch):
    monkeypatch.delenv("GLOSSARY_APPROVAL", raising=False)
    g = ga.apply_proposals({"show": "S"}, [dict(APPLY_PROPOSAL)], run_id="run1")
    assert g["hard_fixes"]["Syrahose"] == "Shirahoshi"


def test_verify_flags_a_write_instead_of_adding_the_name(approving):
    g = base(names=["Doflamingo"])
    out = gv.apply_results(g, {"Doflamingo": {"canonical": "Donquixote Doflamingo", "confidence": "high", "dub_note": ""}})
    assert out["phrases"] == []
    assert out["flagged"]["Doflamingo"] == {"reason": glossary.APPROVAL_REASON, "canonical": "Donquixote Doflamingo"}


def test_policy_queues_a_corroborated_respelling_instead_of_applying_it(approving, tmp_path):
    g = base(names=["Zorro"], flagged={"Zoro": {"reason": "respelling-needs-review", "canonical": "Zorro"}})
    rp.apply_policy(g, str(tmp_path / "g.json"), titles=["Zorro"])
    assert g["hard_fixes"] == {}
    assert "Zoro" in g["flagged"]


def test_policy_does_not_replay_an_automatic_apply_ruling(approving, tmp_path):
    g = base(
        names=["Zorro"],
        flagged={"Zoro": {"reason": "respelling-needs-review", "canonical": "Zorro"}},
        review_rulings={"zoro": {"decision": "apply", "canonical": "Zorro", "by": "auto"}},
    )
    rp.apply_policy(g, str(tmp_path / "g.json"), titles=["Zorro"])
    assert g["hard_fixes"] == {}
    assert "Zoro" in g["flagged"]


def test_an_awaiting_approval_flag_is_never_auto_resolved(approving, tmp_path):
    g = base(flagged={"Bolick": glossary.proposal("Bolick")})
    rp.apply_policy(g, str(tmp_path / "g.json"), titles=["Bolick"])
    assert g["flagged"]["Bolick"]["reason"] == glossary.APPROVAL_REASON
    assert "Bolick" not in g["names"]


def test_the_expiry_sweep_leaves_name_decisions_alone(approving, tmp_path):
    flagged = {"Bolick": dict(glossary.proposal("Bolick"), ts=0)}
    path = tmp_path / "S.json"
    path.write_text(json.dumps(base(flagged=flagged)), encoding="utf-8")
    out = queue_hygiene.sweep_glossaries(str(tmp_path), now=10**10, days=14, limit=500, dry_run=False)
    assert out["expired"] == 0 and out["queued"] == 1
    assert json.loads(path.read_text(encoding="utf-8"))["flagged"] == flagged
