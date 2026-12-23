"""P33 audit-first surface: the feed of automatic decisions and the undo that makes them safe."""

import json
import time

import pytest

from dubtitlerr.core import decisions, unresolved
from dubtitlerr.glossary import draft
from dubtitlerr.review import review_audit

DAY = 86400.0


@pytest.fixture
def env(tmp_path, monkeypatch):
    gloss = tmp_path / "glossaries"
    gloss.mkdir()
    media = tmp_path / "media"
    (media / "Show" / "Season 01").mkdir(parents=True)
    monkeypatch.setenv("GLOSSARY_DIR", str(gloss))
    monkeypatch.setenv("MEDIA_ROOT", str(media))
    monkeypatch.setattr(decisions, "GLOSSARY_DIR", str(gloss))
    return gloss, media


def _expired(media, text, days=20, episode="S01E01"):
    stem = str(media / "Show" / "Season 01" / f"Show - {episode}")
    unresolved.record(stem, "repair", "rejected_guard", original_text=text)
    doc = unresolved.items(stem)
    doc[0]["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * DAY))
    unresolved._rewrite(stem, doc)
    unresolved.expire(stem)
    return stem


def test_feed_is_newest_first_and_every_item_can_be_undone(env):
    _gloss, media = env
    _expired(media, "one")
    _expired(media, "two", episode="S01E02")
    feed = review_audit.feed()
    assert {d["kind"] for d in feed["decisions"]} == {"queue"} and feed["undoable"] == 2
    assert feed["decisions"] == sorted(feed["decisions"], key=lambda d: d["at"], reverse=True)
    assert len({d["id"] for d in feed["decisions"]}) == 2


def test_undo_a_queue_expiry_restores_the_entry_and_audits_it(env):
    _gloss, media = env
    stem = str(media / "Show" / "Season 01" / "Show - S01E01")
    unresolved.record(stem, "repair", "decision_unfittable", original_text="too long")
    doc = unresolved.items(stem)
    doc[0]["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 20 * DAY))
    unresolved._rewrite(stem, doc)
    unresolved.expire(stem)
    assert unresolved.pending(stem) == []

    item = review_audit.feed()["decisions"][0]
    status, _payload = review_audit.undo(item["id"])
    assert status == 200
    assert [e["original_text"] for e in unresolved.pending(stem)] == ["too long"]
    assert unresolved.audit(stem)[0]["kind"] == "undo-expiry"


def test_undo_rejects_an_unknown_or_missing_id(env):
    assert review_audit.undo("deadbeefdeadbeef")[0] == 404
    assert review_audit.undo("")[0] == 400


def _questions(gloss):
    path = str(gloss / "Show.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"show": "Show"}, f)
    draft.save(path, {"entries": [{"name": n, "kind": "undecided", "used": 3, "episodes": 1} for n in ("Vessa", "Tolly")]})
    return path


def test_queues_count_the_questions_the_glossaries_still_have(env):
    gloss, _media = env
    path = _questions(gloss)
    assert review_audit.queues()["glossary"]["queued"] == 2
    draft.save(path, draft.decide(draft.load(path)[1], ["vessa"], True))
    assert review_audit.queues()["glossary"]["queued"] == 1


def test_feed_and_queues_fail_open_on_an_empty_config(env):
    assert review_audit.feed()["decisions"] == []
    assert review_audit.queues()["glossary"]["queued"] == 0


# --- the routes the workspace actually calls ----------------------------------------------


def test_the_audit_routes_are_registered_for_a_reviewer():
    from dubtitlerr.review import review_auth

    assert review_auth.ROUTE_ROLES[("GET", "/api/audit")] == "user"
    assert review_auth.ROUTE_ROLES[("POST", "/api/audit/undo")] == "user"
    assert review_auth.ROUTE_ROLES[("GET", "/api/queues")] == "user"


def test_route_serves_the_feed_and_the_undo_is_real(env, monkeypatch):
    from dubtitlerr.review import review_server as rs

    _gloss, media = env
    monkeypatch.setenv("REVIEW_AUTH", "off")
    monkeypatch.setattr(rs, "ROOTS", [str(media)])
    monkeypatch.setattr(rs, "_STEMS_CACHE", None)
    monkeypatch.setattr(rs, "_QUEUE_CACHE", {})
    stem = _expired(media, "a line")
    _questions(_gloss)

    status, payload = rs.route("GET", "/api/audit", {}, None)
    assert status == 200
    item = payload["decisions"][0]
    assert item["undoable"] is True

    status, payload = rs.route("POST", "/api/audit/undo", {"id": item["id"]}, None, headers={"X-DubTitlerr-Request": "1"})
    assert status == 200 and payload["ok"] is True
    assert [e["original_text"] for e in unresolved.pending(stem)] == ["a line"]

    status, payload = rs.route("GET", "/api/queues", {}, None)
    assert status == 200 and payload["glossary"]["queued"] == 2
