"""reset_state: clear a show's derived history for a clean re-run, with a backup first (#450)."""

import json
import os

import pytest

from dubtitlerr.core import artifact_store as store
from dubtitlerr.core import reset_state

SHOW = "Show (2020) [tvdbid-1]"


@pytest.fixture(autouse=True)
def _fresh_store(monkeypatch, tmp_path):
    monkeypatch.delenv("ARTIFACT_STORE", raising=False)
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    store.reset_connections()
    yield
    store.reset_connections()


def _ep(tmp_path, show, season, n):
    return str(tmp_path / "media" / show / f"Season {season:02d}" / f"ep{n:02d}")


def _seed(stem):
    store.put_json(stem, "words", {"words": [{"text": "hi", "start": 0, "end": 1}]})
    store.put_json(stem, "silence", {"x": 1})
    store.put_json(stem, "done", {"muxed": True, "version": 22, "text_version": 22, "transcribe_version": 4})
    store.put_json(stem, "stages", {"repair": {"outcome": "ok"}})
    store.put_text(stem, "conf", "{}")
    store.put_json(stem, "repair-summary", {"n": 1})


def _args(tmp_path, **kw):
    base = {
        "show": SHOW,
        "season": None,
        "transcripts": False,
        "glossary": False,
        "glossary_dir": str(tmp_path / "gloss"),
        "backup": str(tmp_path / "backup"),
        "apply": False,
    }
    base.update(kw)
    return type("A", (), base)()


def test_dry_run_reports_and_changes_nothing(tmp_path):
    a = _ep(tmp_path, SHOW, 1, 1)
    _seed(a)
    before = store.kinds(a)
    rep = reset_state.run(_args(tmp_path))
    assert rep["episodes"] == 1 and rep["applied"] is False
    assert rep["delete_by_kind"] == {"conf": 1, "repair-summary": 1, "stages": 1}
    assert rep["stamps_marked_text_stale"] == 1
    assert store.kinds(a) == before
    assert not os.path.exists(tmp_path / "backup")


def test_apply_keeps_transcripts_and_marks_the_stamp_text_stale(tmp_path):
    a = _ep(tmp_path, SHOW, 1, 1)
    _seed(a)
    reset_state.run(_args(tmp_path, apply=True))
    assert store.kinds(a) == ["done", "silence", "words"]
    stamp = store.get_json(a, "done")
    assert stamp["text_version"] == 0 and stamp["transcribe_version"] == 4 and stamp["muxed"] is True
    assert os.path.exists(tmp_path / "backup" / "artifacts.db")


def test_transcripts_flag_clears_everything_for_a_fresh_transcription(tmp_path):
    a = _ep(tmp_path, SHOW, 1, 1)
    _seed(a)
    reset_state.run(_args(tmp_path, apply=True, transcripts=True))
    assert store.kinds(a) == []


def test_scope_is_the_show_and_season_only(tmp_path):
    a = _ep(tmp_path, SHOW, 1, 1)
    b = _ep(tmp_path, SHOW, 2, 1)
    c = _ep(tmp_path, "Show (2020) [tvdbid-1] Extra", 1, 1)
    for s in (a, b, c):
        _seed(s)
    rep = reset_state.run(_args(tmp_path, season=1, apply=True))
    assert rep["episodes"] == 1
    assert "stages" not in store.kinds(a)
    assert "stages" in store.kinds(b) and "stages" in store.kinds(c)


def test_backup_directory_is_never_reused(tmp_path):
    a = _ep(tmp_path, SHOW, 1, 1)
    _seed(a)
    reset_state.run(_args(tmp_path, apply=True))
    _seed(a)
    with pytest.raises(SystemExit):
        reset_state.run(_args(tmp_path, apply=True))
    assert "stages" in store.kinds(a)  # refused before changing anything


def test_glossary_keeps_show_wiki_verified_names_and_human_decisions(tmp_path):
    gdir = tmp_path / "gloss"
    gdir.mkdir()
    doc = {
        "show": "Show",
        "wiki": "https://example.invalid/api.php",
        "names": ["Alpha", "Beta"],
        "verified": ["Alpha"],
        "hard_fixes": {"Alfa": "Alpha"},
        "acquired": {"Bolick": {"canonical": "Bolic", "run": "auto:p32"}, "Kept": {"canonical": "Keep", "run": "review"}},
        "review_rulings": {"x": {"decision": "dismiss", "by": "auto"}},
        "initial_prompt": "This is Show, a Japanese anime (English dub). Spell names correctly: Alpha.",
        "prompt_rev": 2,
    }
    (gdir / f"{SHOW}.json").write_text(json.dumps(doc))
    (gdir / f"{SHOW}.acquire-cache.json").write_text("{}")
    (gdir / f"{SHOW}.json.review-audit.jsonl").write_text("")
    (gdir / f"{SHOW}.json.lock").write_text("")
    (gdir / "Other.json").write_text("{}")

    rep = reset_state.run(_args(tmp_path, glossary=True))
    assert rep["glossary"]["dropped"] == {
        "names": 2,
        "hard_fixes": 1,
        "acquired": 1,
        "review_rulings": 1,
        "initial_prompt": 1,
        "prompt_rev": 1,
    }
    assert json.loads((gdir / f"{SHOW}.json").read_text()) == doc  # dry run

    reset_state.run(_args(tmp_path, glossary=True, apply=True))
    new = json.loads((gdir / f"{SHOW}.json").read_text())
    assert new == {
        "show": "Show",
        "wiki": doc["wiki"],
        "verified": ["Alpha"],
        "acquired": {"Kept": {"canonical": "Keep", "run": "review"}},
    }
    left = sorted(os.listdir(gdir))
    assert left == ["Other.json", f"{SHOW}.json", f"{SHOW}.json.lock"]
    backed = sorted(os.listdir(tmp_path / "backup" / "glossaries"))
    assert backed == [f"{SHOW}.acquire-cache.json", f"{SHOW}.json", f"{SHOW}.json.review-audit.jsonl"]
    assert json.loads((tmp_path / "backup" / "glossaries" / f"{SHOW}.json").read_text()) == doc


def test_a_curated_glossary_is_left_alone(tmp_path):
    gdir = tmp_path / "gloss"
    gdir.mkdir()
    doc = {"show": "Show", "_curated": True, "hard_fixes": {"a": "b"}}
    (gdir / f"{SHOW}.json").write_text(json.dumps(doc))
    rep = reset_state.run(_args(tmp_path, glossary=True, apply=True))
    assert rep["glossary"] == {"file": "curated, left alone"}
    assert json.loads((gdir / f"{SHOW}.json").read_text()) == doc


def test_glossary_reset_needs_the_whole_show(tmp_path):
    with pytest.raises(SystemExit):
        reset_state.run(_args(tmp_path, glossary=True, season=1))


def test_a_reset_keeps_what_a_person_accepted_and_refused():
    """Decisions made through the review page's own function still work after the reset (#450)."""
    from dubtitlerr.glossary import glossary, glossary_acquire

    waiting = {"reason": glossary.APPROVAL_REASON, "source": "transcript"}
    doc = {
        "show": "Show",
        "anilist_id": 7,
        "names": ["Korrin", "Mined"],
        "hard_fixes": {"auto": "Automatic"},
        "acquired": {"auto": {"canonical": "Automatic", "run": "auto:p32"}},
        "flagged": {"Corin": {**waiting, "canonical": "Korrin"}, "Bolick": {**waiting, "canonical": "Bolic"}},
    }
    doc = glossary_acquire.record_decision(doc, "Corin", accept=True)
    doc = glossary_acquire.record_decision(doc, "Bolick", accept=False)
    new, _dropped = reset_state.clean_glossary(doc)

    assert new["hard_fixes"] == {"Corin": "Korrin"}
    assert new["names"] == ["Korrin"], "the accepted spelling stays a name; the mined one goes"
    assert new["anilist_id"] == 7
    assert glossary.correct("Corin is here.", glossary.load_dict(new))[0] == "Korrin is here."
    assert set(new["review_rulings"]) == {"corin", "bolick"}, "a refused name is not asked about again"
    assert "auto" not in new["acquired"]
