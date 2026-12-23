"""#537: a person's decisions on a drafted glossary, and GET/POST /api/glossary/draft."""

import json
import os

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
    assert out["wiki"] == "https://x/api.php" and "better_wiki" not in out


def test_a_show_without_a_draft_says_so(gloss):
    os.remove(wiki_build.draft_path(gloss))
    assert get() == (200, {"show": SHOW, "draft": False})
    assert post(decide=["korrin"], keep=True)[0] == 404


def test_answers_are_kept_changed_and_taken_back_and_the_old_file_never_changes(gloss):
    before = open(gloss, "rb").read()
    out = post(role="user", decide=["ubbel", "koren > korrin"], keep=True)[1]
    assert out["decisions"] == {"ubbel": "keep", "koren > korrin": "keep"} and out["left"] == {"names": 0, "misheard": 0}
    assert post(decide=["koren > korrin"], keep=False)[1]["decisions"]["koren > korrin"] == "drop"
    assert post(decide=["ubbel"], keep=None)[1]["left"]["names"] == 1
    assert open(gloss, "rb").read() == before


def test_a_rebuild_keeps_every_answer(gloss, monkeypatch):
    post(decide=["ubbel", "koren > korrin"], keep=True)
    more = [{**ENTRIES[0], "used": 30}, ENTRIES[1], {"name": "Vessa", "kind": "undecided", "used": 2, "episodes": 1}]
    monkeypatch.setattr(wiki_build.wiki_api, "resolve_wiki", lambda *a, **k: "https://x/api.php")
    monkeypatch.setattr(wiki_build, "cached_pages", lambda *a: {"Korrin": {"kind": "character"}})
    monkeypatch.setattr(wiki_build, "episodes", lambda *a: [wiki_build.Episode()] * 2)
    monkeypatch.setattr(wiki_build, "build", lambda *a: more)
    wiki_build.run(gloss, "/media")
    out = get()[1]
    assert out["entries"] == more and out["decisions"] == {"ubbel": "keep", "koren > korrin": "keep"}
    assert out["left"] == {"names": 1, "misheard": 0}
    with glossary_lock.locked(gloss, "webui"):  # a person is deciding right now
        assert wiki_build.run(gloss, "/media")["note"] == "glossary busy"


@pytest.mark.parametrize(
    ("body", "want"),
    [
        ({}, 400),
        ({"decide": [], "keep": True}, 400),
        ({"decide": "korrin", "keep": True}, 400),
        ({"decide": ["korrin"]}, 400),
        ({"decide": ["korrin"], "keep": "yes"}, 400),
        ({"approve": True}, 400),
        ({"add": "Vessa", "kind": "hero"}, 400),
        ({"add": "Vessa"}, 400),
        ({"add": "  ", "kind": "place"}, 400),
        ({"add": 7, "kind": "place"}, 400),
        ({"heard": "Vesser"}, 400),
        ({"heard": "Vessa", "means": "vessa"}, 400),
        ({"heard": "a\u200bb", "means": "Vessa"}, 400),
        ({"add": "Vessa", "kind": "place", "decide": ["korrin"], "keep": True}, 400),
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


# --- What the pipeline reads ----------------------------------------------------


def in_use(path):
    from dubtitlerr.glossary import glossary

    return glossary.load(path)


def test_the_wikis_names_work_at_once_and_only_the_risky_parts_wait(gloss):
    now = in_use(gloss)
    assert now["names"] == ["Korrin"] and now["token_fixes"] == {} and "Übbel" not in now["names"]
    assert "übbel" in now["protected"], "a word nobody ruled on is never changed"
    post(decide=["ubbel", "koren > korrin"], keep=True)
    now = in_use(gloss)
    assert now["names"] == ["Korrin", "Übbel"] and now["token_fixes"] == {"koren": "Korrin"}
    post(decide=["korrin"], keep=False)
    assert in_use(gloss)["names"] == ["Übbel"] and in_use(gloss)["token_fixes"] == {}


def test_without_a_new_glossary_the_old_file_is_read(gloss):
    os.remove(wiki_build.draft_path(gloss))
    assert in_use(gloss)["names"] == ["Old"]


def test_the_prompt_stays_so_no_episode_is_transcribed_again(gloss):
    from dubtitlerr.glossary import glossary

    cfg = {"show": SHOW, "names": ["Old"], "initial_prompt": "Lantern Bay, a dub.", "unanchored_repair": True}
    open(gloss, "w").write(json.dumps(cfg))
    assert (
        glossary.prompt_for(in_use(gloss), SHOW) == glossary.prompt_for(cfg, SHOW) and in_use(gloss)["unanchored_repair"] is True
    )


def test_what_a_person_decided_in_the_earlier_glossary_is_kept_and_guesses_are_not(gloss):
    by_person = {"run": "review", "canonical": "Vessa"}
    cfg = {
        "show": SHOW,
        "names": ["Guess", "Vessa"],
        "hard_fixes": {"vesser": "Vessa", "gess": "Guess"},
        "acquired": {"vesser": by_person, "gess": {"run": "2026", "canonical": "Guess"}},
    }
    open(gloss, "w").write(json.dumps(cfg))
    assert in_use(gloss)["names"] == ["Korrin", "Vessa"] and in_use(gloss)["token_fixes"] == {"vesser": "Vessa"}


def test_dropped_entries_take_their_mishearings_with_them():
    out = draft.view({"entries": ENTRIES, "decisions": {"korrin": "drop", "koren > korrin": "keep"}})
    assert out == {"names": [], "phrases": [], "hard_fixes": {}, "protected": ["Übbel"]}


def test_an_english_word_name_is_known_but_never_pulls_another_word_to_it(monkeypatch):
    monkeypatch.setattr(draft.glossary, "is_english", lambda w: w == "castle")
    out = draft.view({"entries": [{"name": "Castle", "kind": "place", "used": 3, "episodes": 1}]})
    assert out["names"] == [] and out["phrases"] == ["Castle"]


def test_a_protected_word_is_left_alone_and_attracts_nothing():
    from dubtitlerr.glossary import glossary

    names = {"names": ["Elrick"]}
    open_, shut = glossary.load_dict(names), glossary.load_dict({**names, "protected": ["Elricks", "Elrich"]})
    assert glossary.correct("Elrich's here", open_)[1] == 1  # the guess this rule stops
    assert glossary.correct("Elrich's here, Elricks, Elrich!", shut) == ("Elrich's here, Elricks, Elrich!", 0)
    assert glossary.correct("Elrichh", glossary.load_dict({"names": [], "protected": ["Elrich"]})) == ("Elrichh", 0)


def test_the_gate_and_the_fixer_read_the_new_glossary(gloss, monkeypatch):
    from dubtitlerr.pipeline import gate_fix, publish_gate

    open(gloss, "w").write(json.dumps({"show": SHOW, "hard_fixes": {"wrongly": "Guess"}}))
    monkeypatch.setattr(publish_gate, "glossary_for", lambda *_a: gloss)
    before = gate_fix._glossary_fingerprint("x")
    assert publish_gate.glossary_mishears(gloss) == []  # the old file's guess is not read
    post(decide=["koren > korrin"], keep=True)
    assert {m.lower() for m in publish_gate.glossary_mishears(gloss)} == {"koren"}
    assert gate_fix._glossary_fingerprint("x") != before
    fixed, _ = gate_fix.correct_cues([(0.0, 1.0, "Koren, Übbel?")], in_use(gloss))
    assert fixed == [(0.0, 1.0, "Korrin, Übbel?")]


def test_a_name_added_by_hand_is_used_and_survives_a_rebuild(gloss):
    out = post(role="user", add=" Vessa Tarn ", kind="character")[1]
    assert out["entries"][-1] == {"name": "Vessa Tarn", "kind": "character", "used": 0, "episodes": 0}
    post(add="Tolly", kind="place")
    assert in_use(gloss)["names"] == ["Korrin", "Tolly"] and in_use(gloss)["phrases"] == ["Vessa Tarn"]
    made = {"show": SHOW, "wiki": "https://x/api.php", "episodes": 3, "entries": [ENTRIES[0], {**ENTRIES[1], "name": "Tolly"}]}
    draft.save(gloss, draft.rebuilt(gloss, made))
    assert in_use(gloss)["names"] == ["Korrin", "Tolly"], "the subtitles use it now, and a person said it is a name"
    assert in_use(gloss)["phrases"] == ["Vessa Tarn"]
    post(decide=["vessa tarn"], keep=False)
    assert in_use(gloss)["phrases"] == []


def test_adding_a_name_it_asks_about_answers_the_question(gloss):
    out = post(add="Übbel", kind="character")[1]
    assert len(out["entries"]) == len(ENTRIES) and out["decisions"] == {"ubbel": "keep"}


def test_the_wiki_found_for_the_show_is_known_to_every_step(gloss):
    from dubtitlerr.glossary import glossary

    assert glossary.load(gloss)["wiki"] == "https://x/api.php"
    open(gloss, "w").write(json.dumps({"show": SHOW, "wiki": "https://mine/api.php"}))
    assert glossary.load(gloss)["wiki"] == "https://mine/api.php", "the one saved on the page comes first"


def test_a_correction_by_hand_is_applied_shown_and_taken_back(gloss):
    out = post(role="user", heard="Free Ren", means="Korrin")[1]
    assert out["corrections"] == {"Free Ren": "Korrin"} and in_use(gloss)["phrase_fixes"] == {"free ren": "Korrin"}
    draft.save(gloss, draft.rebuilt(gloss, {"show": SHOW, "wiki": None, "episodes": 3, "entries": ENTRIES}))
    assert get()[1]["corrections"] == {"Free Ren": "Korrin"}, "a rebuild keeps it"
    post(heard="free ren", means="Vessa")
    assert get()[1]["corrections"] == {"free ren": "Vessa"}, "one correction for one text"
    assert post(heard="Free Ren", means=None)[1]["corrections"] == {} and in_use(gloss)["phrase_fixes"] == {}


def test_a_typed_correction_wins_over_a_suggested_one(gloss):
    post(decide=["koren > korrin"], keep=True)
    post(heard="Koren", means="Vessa")
    assert in_use(gloss)["token_fixes"] == {"koren": "Vessa"}


def test_a_correction_accepted_in_the_review_is_listed_and_can_be_taken_back(gloss):
    cfg = {"show": SHOW, "hard_fixes": {"vesser": "Vessa"}, "acquired": {"vesser": {"run": "review", "canonical": "Vessa"}}}
    open(gloss, "w").write(json.dumps(cfg))
    assert get()[1]["corrections"] == {"vesser": "Vessa"}
    assert post(heard="vesser", means=None)[1]["corrections"] == {} and in_use(gloss)["token_fixes"] == {}
