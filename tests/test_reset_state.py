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


def test_a_glossary_built_from_the_wiki_is_left_alone(tmp_path):
    gdir = tmp_path / "gloss"
    gdir.mkdir()
    doc = {"show": "Show", "decisions": {"mira": "keep"}, "entries": [{"name": "Mira", "kind": "undecided"}]}
    (gdir / f"{SHOW}.json").write_text(json.dumps(doc))
    rep = reset_state.run(_args(tmp_path, glossary=True, apply=True))
    assert rep["glossary"] == {"file": "built from the wiki, left alone"}
    assert json.loads((gdir / f"{SHOW}.json").read_text()) == doc


def test_glossary_reset_needs_the_whole_show(tmp_path):
    with pytest.raises(SystemExit):
        reset_state.run(_args(tmp_path, glossary=True, season=1))


def test_a_reset_keeps_what_a_person_accepted():
    """What a person accepted in the review, or in an earlier version's glossary, still works after the reset (#450)."""
    from dubtitlerr.glossary import glossary

    doc = {
        "show": "Show",
        "anilist_id": 7,
        "names": ["Korrin", "Mined"],
        "hard_fixes": {"auto": "Automatic", "Corin": "Korrin"},
        "acquired": {"auto": {"canonical": "Automatic", "run": "auto:p32"}, "Corin": {"canonical": "Korrin", "run": "review"}},
    }
    new, _dropped = reset_state.clean_glossary(doc)
    assert new["hard_fixes"] == {"Corin": "Korrin"}
    assert new["names"] == ["Korrin"], "the accepted spelling stays a name; the mined one goes"
    assert new["anilist_id"] == 7
    assert glossary.correct("Corin is here.", glossary.load_dict(new))[0] == "Korrin is here."
    assert "auto" not in new["acquired"]


def test_the_library_folder_or_a_season_never_counts_as_a_show(tmp_path):
    _seed(_ep(tmp_path, SHOW, 1, 1))
    _seed(_ep(tmp_path, "Other", 1, 1))
    _seed(str(tmp_path / "media" / SHOW / "movie"))
    _seed(str(tmp_path / "media" / SHOW / "Specials" / "s1"))
    assert len(reset_state.stems_in_scope(SHOW, None)) == 3
    assert reset_state.stems_in_scope("media", None) == []
    assert reset_state.stems_in_scope(tmp_path.name, None) == []
    for name in ("Season 01", "Specials", "..", ".", "a\\b", " "):
        with pytest.raises(SystemExit):
            reset_state.main(["--show", name])


def test_a_show_whose_name_starts_the_same_keeps_its_files(tmp_path):
    names = ("Show.json", "Show.lastrun.json", "Show.json.bak-1", "Show.2.json", "Show.2.lastrun.json", "Show.json.lock")
    for name in names:
        (tmp_path / name).write_text("{}")
    beside = [os.path.basename(f) for f in reset_state.glossary_files(str(tmp_path), "Show")[1]]
    assert beside == ["Show.json.bak-1", "Show.lastrun.json"]


def test_a_glossary_in_use_is_not_reset(tmp_path, monkeypatch):
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "0")
    _seed(_ep(tmp_path, SHOW, 1, 1))
    main = tmp_path / "gloss" / f"{SHOW}.json"
    main.parent.mkdir()
    main.write_text('{"show": "x", "names": ["A"]}')
    with reset_state.glossary_lock.locked(str(main), "webui"), pytest.raises(SystemExit):
        reset_state.run(_args(tmp_path, glossary=True, apply=True))
    assert json.loads(main.read_text())["names"] == ["A"]
    assert store.exists(_ep(tmp_path, SHOW, 1, 1), "conf")


def test_an_unfinished_subtitle_moves_to_the_backup_and_the_published_one_stays(tmp_path):
    """#450: generation skips an episode that has a working subtitle, so a held episode's old
    attempt was published, unrepaired, by the first pass after a reset."""
    a, other = _ep(tmp_path, SHOW, 1, 1), _ep(tmp_path, "Other Show", 1, 1)
    for stem in (a, other):
        _seed(stem)
        os.makedirs(os.path.dirname(stem), exist_ok=True)
        for suffix in (".eng.dubtitles.ass.work", ".eng.dubtitles.srt.work", ".eng.dubtitles.ass"):
            with open(stem + suffix, "w") as f:
                f.write(suffix)
    assert reset_state.run(_args(tmp_path))["unfinished_subtitles_moved"] == 2
    assert os.path.exists(a + ".eng.dubtitles.ass.work")  # a dry run moves nothing

    reset_state.run(_args(tmp_path, apply=True))
    assert sorted(os.listdir(os.path.dirname(a))) == ["ep01.eng.dubtitles.ass"]
    assert len(os.listdir(os.path.dirname(other))) == 3
    saved = [f for _, _, files in os.walk(tmp_path / "backup" / "unfinished") for f in files]
    assert sorted(saved) == ["ep01.eng.dubtitles.ass.work", "ep01.eng.dubtitles.srt.work"]


def test_an_unfinished_subtitle_under_the_output_root_is_moved_too(tmp_path, monkeypatch):
    a = _ep(tmp_path, SHOW, 1, 1)
    _seed(a)
    monkeypatch.setattr(reset_state.common, "MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setattr(reset_state.common, "OUTPUT_ROOT", str(tmp_path / "out"))
    assert reset_state.run(_args(tmp_path))["unfinished_subtitles_moved"] == 0
    assert not os.path.exists(tmp_path / "out")  # looking creates no folders
    work = a.replace(str(tmp_path / "media"), str(tmp_path / "out")) + ".eng.dubtitles.srt.work"
    os.makedirs(os.path.dirname(work))
    open(work, "w").close()
    reset_state.run(_args(tmp_path, apply=True))
    assert not os.path.exists(work)


def test_a_reset_says_how_many_episodes_it_left_out(tmp_path):
    _seed(_ep(tmp_path, SHOW, 1, 1))
    _seed(str(tmp_path / "media" / SHOW / "OVA" / "o1"))
    report = reset_state.run(_args(tmp_path))
    assert (report["episodes"], report["episodes_left_out"]) == (1, 1)
    report = reset_state.run(_args(tmp_path, show="media"))
    assert (report["episodes"], report["episodes_left_out"]) == (0, 2)


@pytest.mark.parametrize("kind", ["sidecar-pending", "mux-recovery"])
def test_an_interrupted_delivery_stops_the_reset(tmp_path, kind):
    """#619: its record is the only trace of where the good copy is."""
    stem = _ep(tmp_path, SHOW, 1, 1)
    _seed(stem)
    store.put_json(stem, kind, {"kept": "x"})
    assert reset_state.run(_args(tmp_path))["interrupted_deliveries"] == 1
    with pytest.raises(SystemExit, match="nothing was reset"):
        reset_state.run(_args(tmp_path, apply=True))
    assert store.exists(stem, kind)
    assert store.exists(stem, "conf")
    assert not (tmp_path / "backup").exists()
