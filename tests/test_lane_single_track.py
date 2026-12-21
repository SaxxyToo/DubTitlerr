"""tools/lane_single_track.py: one dubtitle track on caption-lane episodes, never zero."""

import os

import pytest

from dubtitlerr.core import artifact_store
from dubtitlerr.pipeline import caption_lane
from tools import lane_single_track as t


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "pipeline_is_live", lambda: False)
    root = tmp_path / "media"
    (root / "Show" / "Season 01").mkdir(parents=True)
    store = str(tmp_path / "artifacts.db")

    def episode(n, source, ours=True, sourced=(".dub.en.srt",)):
        stem = str(root / "Show" / "Season 01" / f"Show - S01E0{n}")
        artifact_store.put_json(stem, caption_lane.TEXT_SOURCE_KIND, {"source": source}, path=store)
        if ours:
            with open(stem + ".eng.dubtitles.srt", "w") as f:
                f.write("1\n00:00:01,000 --> 00:00:02,000\nx\n")
        for s in sourced:
            with open(stem + s, "w") as f:
                f.write("sourced " + s)
        return stem

    return root, store, tmp_path / "archive", episode


def test_only_a_published_caption_lane_episode_loses_its_dub_en_file(lib):
    root, store, archive, episode = lib
    lane = episode(1, caption_lane.SOURCE_CAPTIONS, sourced=(".dub.en.srt", ".dub.en.ass"))
    whisper = episode(2, caption_lane.SOURCE_ASR)
    unpublished = episode(3, caption_lane.SOURCE_CAPTIONS, ours=False)
    args = ["plan", "--root", str(root), "--archive", str(archive), "--store", store]
    assert t.main(args) == 0  # dry run
    assert os.path.exists(lane + ".dub.en.srt")
    assert t.main(args + ["--apply"]) == 0
    assert not os.path.exists(lane + ".dub.en.srt") and not os.path.exists(lane + ".dub.en.ass")
    assert os.path.exists(lane + ".eng.dubtitles.srt")  # ours stays: one track, never zero
    assert os.path.exists(whisper + ".dub.en.srt")  # a whisper episode keeps both
    assert os.path.exists(unpublished + ".dub.en.srt")  # nothing of ours yet: keep the old one
    rel = os.path.relpath(lane + ".dub.en.srt", root)
    assert (archive / rel).read_text() == "sourced .dub.en.srt"
    assert len((archive / "manifest.tsv").read_text().splitlines()) == 2


def test_restore_puts_every_file_back_and_never_overwrites(lib):
    root, store, archive, episode = lib
    lane = episode(1, caption_lane.SOURCE_CAPTIONS)
    t.main(["plan", "--root", str(root), "--archive", str(archive), "--store", store, "--apply"])
    assert t.restore(str(archive), apply=False) == {"rows": 1, "restored": 0, "would_restore": 1, "skipped": 0}
    with open(lane + ".dub.en.srt", "w") as f:
        f.write("a new file appeared")
    assert t.restore(str(archive), apply=True)["skipped"] == 1
    os.remove(lane + ".dub.en.srt")
    assert t.restore(str(archive), apply=True)["restored"] == 1
    assert open(lane + ".dub.en.srt").read() == "sourced .dub.en.srt"


def test_the_archive_may_not_sit_inside_the_media_root(lib):
    root, store, _archive, episode = lib
    episode(1, caption_lane.SOURCE_CAPTIONS)
    assert t.main(["plan", "--root", str(root), "--archive", str(root / "archive"), "--store", store, "--apply"]) == 2


def test_apply_refuses_while_the_pipeline_runs(lib, monkeypatch):
    root, store, archive, episode = lib
    lane = episode(1, caption_lane.SOURCE_CAPTIONS)
    monkeypatch.setattr(t, "pipeline_is_live", lambda: True)
    assert t.main(["plan", "--root", str(root), "--archive", str(archive), "--store", store, "--apply"]) == 2
    assert os.path.exists(lane + ".dub.en.srt")
