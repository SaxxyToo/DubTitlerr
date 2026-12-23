"""#450 show-level glossary approval: sources, Approve/Withdraw through the web API, the
transcription hold, the audit gate and the proposal notice. GLOSSARY_DIR is always a tmp_path."""

import hashlib
import json
import re
from pathlib import Path

import pytest

from dubtitlerr.core import decisions
from dubtitlerr.glossary import approval, glossary
from dubtitlerr.review import review_glossary

SHOW = "Frieren"


@pytest.fixture
def gdir(tmp_path, monkeypatch):
    d = tmp_path / "glossaries"
    d.mkdir()
    monkeypatch.setattr(decisions, "GLOSSARY_DIR", str(d))
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "0")
    return d


def _put(gdir, cfg):
    p = gdir / f"{SHOW}.json"
    p.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return p


def _version(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def proposal_glossary():
    return {
        "show": SHOW,
        "names": ["Frieren", "Himmel", "Fern"],
        "phrases": [],
        "verified": ["Frieren", "Himmel"],
        "hard_fixes": {"freeren": "Frieren", "himel": "Himmel"},
        "acquired": {"himel": {"canonical": "Himmel", "run": "run1"}, "fernn": {"canonical": "Fern", "run": "review"}},
        "flagged": {
            "Stark": glossary.proposal("Stark"),
            "Heiter": glossary.proposal("Heiter"),
            "Usop": {"reason": "respelling-needs-review", "canonical": "Usopp"},
        },
    }


def test_sources_label_every_entry():
    src = approval.sources(proposal_glossary())
    assert src["names"] == {"Frieren": "wiki", "Himmel": "wiki", "Fern": "person"}
    assert src["hard_fixes"] == {"freeren": "no-record", "himel": "acquire"}


def test_the_detail_reports_approval_state_proposals_and_sources(gdir):
    _put(gdir, proposal_glossary())
    status, data = review_glossary.read_show(SHOW)
    assert status == 200
    assert data["approval"] is None
    assert data["proposals"] == 2
    assert data["sources"]["names"]["Fern"] == "person"


def test_the_show_list_marks_what_awaits_approval(gdir):
    _put(gdir, proposal_glossary())
    status, data = review_glossary.handle("GET", "/api/glossary", {})
    assert data["approval"] == {SHOW: "awaiting"}


def test_approve_accepts_the_proposals_and_records_who(gdir):
    p = _put(gdir, proposal_glossary())
    status, data = review_glossary.handle(
        "POST",
        "/api/glossary",
        {"show": SHOW, "op": "approve", "expected_version": _version(p)},
        operator="user:owner",
        role="admin",
    )
    assert status == 200, data
    assert data["approval"] == {"state": "approved", "accepted": 2, "left": 0}
    disk = json.loads(p.read_text(encoding="utf-8"))
    assert {"Stark", "Heiter"} <= set(disk["names"])
    assert set(disk["flagged"]) == {"Usop"}  # a non-approval flag is untouched
    assert disk["approval"]["state"] == "approved" and disk["approval"]["by"] == "user:owner"
    _, listed = review_glossary.handle("GET", "/api/glossary", {})
    assert listed["approval"] == {SHOW: "approved"}


def test_only_an_admin_approves(gdir):
    p = _put(gdir, proposal_glossary())
    status, data = review_glossary.handle(
        "POST", "/api/glossary", {"show": SHOW, "op": "approve", "expected_version": _version(p)}, role="user"
    )
    assert status == 403
    assert "approval" not in json.loads(p.read_text(encoding="utf-8"))


def test_approve_refuses_a_stale_version(gdir):
    _put(gdir, proposal_glossary())
    status, _ = review_glossary.handle(
        "POST", "/api/glossary", {"show": SHOW, "op": "approve", "expected_version": "x"}, role="admin"
    )
    assert status == 409


def test_an_approval_can_be_withdrawn(gdir):
    cfg = proposal_glossary()
    cfg["approval"] = {"state": "approved", "at": "t", "by": "user:owner"}
    p = _put(gdir, cfg)
    status, _ = review_glossary.handle(
        "POST", "/api/glossary", {"show": SHOW, "op": "withdraw", "expected_version": _version(p)}, role="admin"
    )
    assert status == 200
    assert json.loads(p.read_text())["approval"]["state"] == "withdrawn"


def test_a_show_without_subtitles_gets_an_empty_glossary_it_can_be_approved_with(gdir):
    """The file holds the show's settings and what a person accepts, so every show has one."""
    p = gdir / f"{SHOW}.json"
    assert approval.main(["ensure", str(p)]) == 0
    assert review_glossary.list_shows() == [SHOW] and approval.is_starter(json.loads(p.read_text()))
    body = {"show": SHOW, "op": "approve", "expected_version": _version(p)}
    assert review_glossary.handle("POST", "/api/glossary", body, role="admin")[0] == 200
    before = p.read_bytes()
    approval.main(["ensure", str(p)])  # an existing file is never touched
    assert p.read_bytes() == before


def test_the_sweeps_audit_changes_nothing(gdir, monkeypatch):
    from dubtitlerr.glossary import glossary_audit

    p = _put(gdir, proposal_glossary())
    before = p.read_bytes()
    monkeypatch.setattr("sys.argv", ["glossary_audit", str(p)])
    with pytest.raises(SystemExit):
        glossary_audit.main()
    assert p.read_bytes() == before


def test_the_sweep_gives_every_show_a_file_then_builds_its_glossary_and_runs_nothing_else():
    text = (Path(__file__).resolve().parent.parent / "gen_loop.sh").read_text(encoding="utf-8")
    assert text.index("dubtitlerr.glossary.approval ensure") < text.index("dubtitlerr.glossary.wiki_build")
    assert sorted(set(re.findall(r"dubtitlerr\.glossary\.(\w+)", text))) == ["approval", "wiki_build"]
