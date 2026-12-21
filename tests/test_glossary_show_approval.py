"""#450 show-level glossary approval: sources, Approve/Withdraw through the web API, the
transcription hold, the audit gate and the proposal notice. GLOSSARY_DIR is always a tmp_path."""

import hashlib
import json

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
    monkeypatch.setenv("GLOSSARY_APPROVAL", "1")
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
    assert data["approval_required"] is True and data["approval"] is None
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


def test_withdraw_puts_the_show_back_on_hold(gdir):
    cfg = proposal_glossary()
    cfg["approval"] = {"state": "approved", "at": "t", "by": "user:owner"}
    p = _put(gdir, cfg)
    assert approval.held(str(p)) == ""
    status, _ = review_glossary.handle(
        "POST", "/api/glossary", {"show": SHOW, "op": "withdraw", "expected_version": _version(p)}, role="admin"
    )
    assert status == 200
    assert approval.held(str(p))


def test_held_only_with_the_setting_on(gdir, monkeypatch, tmp_path):
    p = _put(gdir, proposal_glossary())
    assert approval.held(str(p))
    assert approval.held(str(tmp_path / "missing.json"))
    monkeypatch.delenv("GLOSSARY_APPROVAL")
    assert approval.held(str(p)) == ""


def test_count_and_notify_report_new_proposals(gdir, monkeypatch, capsys):
    p = _put(gdir, proposal_glossary())
    assert approval.main(["count", str(p)]) == 0
    assert capsys.readouterr().out.strip() == "2"
    sent = []
    from dubtitlerr.core import notify

    monkeypatch.setattr(notify, "emit", lambda event, summary, **kw: sent.append((event, kw["counts"])) or [])
    approval.main(["notify", str(p), "2"])
    assert sent == []
    approval.main(["notify", str(p), "0"])
    assert sent == [("review.pending", {"glossary_proposals": 2, "new": 2})]


def test_the_audit_does_not_remove_names_under_approval(gdir, monkeypatch, capsys):
    from dubtitlerr.glossary import glossary_audit

    p = _put(gdir, proposal_glossary())
    before = p.read_bytes()
    monkeypatch.setattr("sys.argv", ["glossary_audit", str(p), "--fix"])
    with pytest.raises(SystemExit):
        glossary_audit.main()
    assert "approval on: reporting only" in capsys.readouterr().out
    assert p.read_bytes() == before
