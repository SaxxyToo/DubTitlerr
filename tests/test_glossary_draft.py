"""#537: a person's decisions on a drafted glossary, and GET/POST /api/glossary/draft."""

import json

import pytest

from dubtitlerr.core import decisions
from dubtitlerr.glossary import draft, glossary_lock, wiki_build
from dubtitlerr.review import review_auth, review_glossary
from dubtitlerr.review import review_server as rs

SHOW = "Lantern Bay"
ROW = {"heard": "Koren", "means": "Korrin", "times": 3, "confirmed": 2}
ENTRIES = [
    {"name": "Korrin", "kind": "character", "wiki_page": "Korrin", "used": 9, "episodes": 2, "misheard_as": [ROW]},
    {"name": "Übbel", "kind": "undecided", "used": 4, "episodes": 1},
]


@pytest.fixture
def gloss(tmp_path, monkeypatch):
    d = tmp_path / "glossaries"
    d.mkdir()
    monkeypatch.setattr(decisions, "GLOSSARY_DIR", str(d))
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "0")
    path = d / f"{SHOW}.json"
    path.write_text(json.dumps({"show": SHOW, "names": ["Old"]}))
    draft.save(str(path), {"show": SHOW, "wiki": "https://x/api.php", "episodes": 2, "entries": ENTRIES})
    return str(path)


def get():
    return review_glossary.handle("GET", "/api/glossary/draft", {"show": SHOW})


def post(role="admin", **body):
    body = {"show": SHOW, "expected_version": get()[1].get("version"), **body}
    return review_glossary.handle("POST", "/api/glossary/draft", body, operator="session:sam", role=role)


def test_the_page_gets_the_entries_and_what_is_left_to_answer(gloss):
    status, out = get()
    assert status == 200 and out["entries"] == ENTRIES and out["left"] == {"names": 1, "misheard": 1}
    assert out["wiki"] == "https://x/api.php" and "better_wiki" not in out and "approved" not in out


def test_a_show_without_a_draft_says_so(gloss):
    import os

    os.remove(wiki_build.draft_path(gloss))
    assert get() == (200, {"show": SHOW, "draft": False})
    assert post(decide=["korrin"], keep=True)[0] == 404


def test_answers_are_kept_changed_and_taken_back_and_the_glossary_in_use_never_changes(gloss):
    before = open(gloss, "rb").read()
    out = post(role="user", decide=["ubbel", "koren > korrin"], keep=True)[1]
    assert out["decisions"] == {"ubbel": "keep", "koren > korrin": "keep"} and out["left"] == {"names": 0, "misheard": 0}
    assert post(decide=["koren > korrin"], keep=False)[1]["decisions"]["koren > korrin"] == "drop"
    assert post(decide=["ubbel"], keep=None)[1]["left"]["names"] == 1
    assert open(gloss, "rb").read() == before


def test_a_rebuild_keeps_every_answer_and_the_approval(gloss, monkeypatch):
    post(decide=["ubbel", "koren > korrin"], keep=True)
    post(approve=True)
    more = [{**ENTRIES[0], "used": 30}, ENTRIES[1], {"name": "Vessa", "kind": "undecided", "used": 2, "episodes": 1}]
    monkeypatch.setattr(wiki_build.glossary_verify, "resolve_wiki", lambda *a, **k: "https://x/api.php")
    monkeypatch.setattr(wiki_build, "cached_pages", lambda *a: {"Korrin": {"kind": "character"}})
    monkeypatch.setattr(wiki_build, "episodes", lambda *a: [wiki_build.Episode()])
    monkeypatch.setattr(wiki_build, "build", lambda *a: more)
    wiki_build.run(gloss, "/media")
    out = get()[1]
    assert out["entries"] == more and out["decisions"] == {"ubbel": "keep", "koren > korrin": "keep"}
    assert out["approved"]["by"] == "session:sam" and out["left"] == {"names": 1, "misheard": 0}
    with glossary_lock.locked(gloss, "webui"):  # a person is deciding right now
        assert wiki_build.run(gloss, "/media")["note"] == "glossary busy"


def test_approving_is_for_admins_and_can_be_withdrawn(gloss):
    assert post(role="user", approve=True)[0] == 403
    assert post(approve=True)[1]["approved"]["by"] == "session:sam"
    assert "approved" not in post(approve=False)[1]


@pytest.mark.parametrize(
    ("body", "want"),
    [
        ({}, 400),
        ({"decide": ["korrin"], "keep": True, "approve": True}, 400),
        ({"decide": [], "keep": True}, 400),
        ({"decide": "korrin", "keep": True}, 400),
        ({"decide": ["korrin"]}, 400),
        ({"decide": ["korrin"], "keep": "yes"}, 400),
        ({"approve": "yes"}, 400),
        ({"decide": ["nobody"], "keep": True}, 409),
        ({"decide": ["korrin"], "keep": True, "expected_version": "old"}, 409),
        ({"decide": ["korrin"], "keep": True, "show": "../x"}, 400),
        ({"decide": ["korrin"], "keep": True, "show": "Nope"}, 404),
        ({"decide": ["x" * 70000], "keep": True}, 413),
    ],
)
def test_a_wrong_request_changes_nothing(gloss, body, want):
    before = open(wiki_build.draft_path(gloss), "rb").read()
    assert post(**body)[0] == want
    assert open(wiki_build.draft_path(gloss), "rb").read() == before


def test_a_busy_glossary_is_a_503(gloss):
    with glossary_lock.locked(gloss, "wiki-build"):
        assert post(decide=["korrin"], keep=False)[0] == 503


def test_the_draft_is_not_listed_as_a_glossary(gloss):
    assert review_glossary.list_shows() == [SHOW]


def test_the_routes_are_served_to_a_signed_in_user(gloss, tmp_path, monkeypatch):
    assert ("POST", "/api/glossary/draft") in rs._JSON_REQUIRED
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(review_auth, "SCRYPT_N", 2**4)
    review_auth.create_user("alice", "user", "user-password-10ch")
    headers = {"Cookie": f"dubtitlerr_session={review_auth.sessions().create('alice', False)}", "X-DubTitlerr-Request": "1"}
    status, out, _ = rs.route_full("GET", "/api/glossary/draft", {"show": SHOW}, None, headers=headers)
    assert status == 200 and out["draft"] is True
    body = {"show": SHOW, "expected_version": out["version"], "decide": ["ubbel"], "keep": True}
    assert rs.route_full("POST", "/api/glossary/draft", body, None, headers=headers)[0] == 200
    assert rs.route_full("GET", "/api/glossary/draft", {"show": SHOW}, None, headers={})[0] == 401
