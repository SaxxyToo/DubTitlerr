"""#429: the pipeline builds its subtitle under a name players ignore, and the delivered
file changes only at publish."""

import os

import pytest

from dubtitlerr.core import common, media_select, names
from dubtitlerr.pipeline import generate, mux

SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"
OLD = "1\n00:00:01,000 --> 00:00:02,000\nLast version\n"


@pytest.fixture(autouse=True)
def _dubbed_show(monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "original_state", lambda stem, video=None: (media_select.ORIGINAL_DUBBED, "test"))
    monkeypatch.setattr(generate, "original_state", lambda video: (media_select.ORIGINAL_DUBBED, "test"))


def _video(tmp_path):
    v = tmp_path / "ep01.mkv"
    v.write_bytes(b"x" * 100)
    return str(v)


def _sidecar(monkeypatch):
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setenv("OUTPUT_MODE", "sidecar")


def test_no_working_name_ends_in_a_subtitle_extension():
    for s in names.WORK_SUFFIXES:
        assert not s.endswith((".srt", ".ass", ".ssa", ".vtt", ".sub"))
    assert names.is_ass("x" + names.WORK_ASS) and not names.is_ass("x" + names.WORK_SRT)
    assert names.stem_of("/a/ep" + names.WORK_SRT) == "/a/ep"


def test_publish_swaps_the_working_file_into_the_delivered_name(tmp_path, monkeypatch):
    _sidecar(monkeypatch)
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + names.WORK_SRT, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"
    assert open(stem + names.HOUSE_SRT, encoding="utf-8").read() == SRT
    assert not names.work_files(stem)
    assert mux.process(v, apply=True) == "already-sidecar"


def test_a_republish_replaces_the_delivered_file_in_one_swap(tmp_path, monkeypatch):
    """The old delivery stays visible until the new one replaces it: no gap."""
    _sidecar(monkeypatch)
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + names.HOUSE_SRT, "w", encoding="utf-8") as f:
        f.write(OLD)
    common.write_stamp(stem + common.STAMP_SUFFIX, v, mode="sidecar")
    monkeypatch.setattr(common, "TEXT_VERSION", common.TEXT_VERSION + 1)  # version bump
    # generate's stale-version clean-up leaves the delivered file alone
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(v) == "no-eng-dub"
    assert open(stem + names.HOUSE_SRT, encoding="utf-8").read() == OLD
    # nothing to publish yet: the merge pass skips it and the old file stays
    assert mux.has_work(stem) is False
    assert open(stem + names.HOUSE_SRT, encoding="utf-8").read() == OLD
    # the rebuilt working file publishes over it
    with open(stem + names.WORK_SRT, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"
    assert open(stem + names.HOUSE_SRT, encoding="utf-8").read() == SRT


def test_publishing_the_other_extension_removes_our_previous_delivery(tmp_path, monkeypatch):
    _sidecar(monkeypatch)
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + names.HOUSE_ASS, "w", encoding="utf-8") as f:
        f.write("[Script Info]\n")
    with open(stem + names.WORK_SRT, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"
    assert os.path.exists(stem + names.HOUSE_SRT)
    assert not os.path.exists(stem + names.HOUSE_ASS)


def test_a_custom_suffix_never_removes_a_file_it_did_not_write(tmp_path, monkeypatch):
    _sidecar(monkeypatch)
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".en")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + ".en.ass", "w", encoding="utf-8") as f:
        f.write("[Script Info]\nsomebody else's\n")
    with open(stem + names.WORK_SRT, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"
    assert os.path.exists(stem + ".en.srt")
    assert os.path.exists(stem + ".en.ass")


def test_a_legacy_working_copy_is_adopted_by_copy(tmp_path, monkeypatch):
    """Pre-#429 work in flight sits at the delivered name with no current stamp."""
    _sidecar(monkeypatch)
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + names.HOUSE_SRT, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.has_work(stem) is True
    assert open(stem + names.WORK_SRT, encoding="utf-8").read() == SRT
    assert open(stem + names.HOUSE_SRT, encoding="utf-8").read() == SRT  # a copy, not a move


def test_a_delivered_episode_is_never_adopted(tmp_path, monkeypatch):
    _sidecar(monkeypatch)
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + names.WORK_SRT, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"
    assert mux.has_work(stem) is False
    assert not names.work_files(stem)


def test_a_stale_version_delivery_is_not_adopted(tmp_path, monkeypatch):
    """That file is last version's output: generate rebuilds it instead."""
    _sidecar(monkeypatch)
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + names.HOUSE_SRT, "w", encoding="utf-8") as f:
        f.write(OLD)
    common.write_stamp(stem + common.STAMP_SUFFIX, v, mode="sidecar")
    monkeypatch.setattr(common, "TEXT_VERSION", common.TEXT_VERSION + 1)
    assert common.legacy_work_source(stem, v, "sidecar") is None
    assert mux.has_work(stem) is False
    assert not names.work_files(stem)
