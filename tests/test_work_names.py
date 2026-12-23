"""#429: the pipeline builds its subtitle under a name players ignore, and the delivered
file changes only at publish."""

import os

import pytest

from dubtitlerr.core import artifact_store, common, media_select, names, reset_state
from dubtitlerr.pipeline import generate, generate_scope, mux, publish_gate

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
    artifact_store.put_json(stem, "conf", [])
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


def _deliver(tmp_path, monkeypatch, video="ep01.mkv"):
    """One episode, transcribed and published beside its video."""
    _sidecar(monkeypatch)
    v = tmp_path / video
    v.write_bytes(b"x" * 100)
    stem = os.path.splitext(str(v))[0]
    artifact_store.put_json(stem, "conf", [])
    generate.write_words(stem, [{"start": 1.0, "end": 2.0, "text": "Hello"}], [], 60.0)
    with open(stem + names.WORK_SRT, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(str(v), apply=True) == "sidecar"
    assert mux.delivered(stem) is True
    return str(v), stem


def test_a_replaced_video_is_transcribed_again_not_given_its_old_subtitle(tmp_path, monkeypatch):
    """#666: Sonarr swaps in another cut; the old file's timing and words are not its own."""
    v, stem = _deliver(tmp_path, monkeypatch)
    with open(v, "wb") as f:
        f.write(b"y" * 250)
    assert mux.delivered(stem) is False
    assert mux.has_work(stem) is False, "the merge pass has nothing to publish yet"
    assert generate_scope._tier_for_file(v) == "transcribe"
    assert common.legacy_work_source(stem, v) is None
    assert open(stem + names.HOUSE_SRT, encoding="utf-8").read() == SRT  # viewers keep it until then


@pytest.mark.parametrize("flags", [[], ["--transcripts"]])
def test_a_reset_show_does_not_get_its_old_subtitle_back(tmp_path, monkeypatch, flags):
    show = tmp_path / "Show (2020)"
    show.mkdir()
    v, stem = _deliver(show, monkeypatch)
    monkeypatch.setattr("sys.argv", ["reset_state", "--show", "Show (2020)", "--backup", str(tmp_path / "bk"), "--apply", *flags])
    reset_state.main()
    assert mux.has_work(stem) is False
    assert not names.work_files(stem)
    assert generate_scope._tier_for_file(v) == ("transcribe" if flags else "text")


def test_a_reopened_episode_is_still_published_again(tmp_path, monkeypatch):
    """A review verdict drops the stamp and keeps the cards; the merge pass takes it from there."""
    _, stem = _deliver(tmp_path, monkeypatch)
    artifact_store.delete(stem, "done")
    assert mux.has_work(stem) is True


def test_a_deleted_subtitle_is_made_again_from_the_stored_words(tmp_path, monkeypatch):
    """#670: the stamp describes the video, so it alone cannot tell that the subtitle is gone."""
    v, stem = _deliver(tmp_path, monkeypatch)
    assert generate_scope._tier_for_file(v) is None
    os.unlink(stem + names.HOUSE_SRT)
    assert mux.delivered(stem) is False
    assert generate_scope._tier_for_file(v) == "text", "no second transcription"


def test_a_subtitle_under_the_output_root_is_not_missing(tmp_path, monkeypatch):
    v, stem = _deliver(tmp_path, monkeypatch)
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(common, "MEDIA_ROOT", str(tmp_path))
    monkeypatch.setattr(common, "OUTPUT_ROOT", str(out))
    os.rename(stem + names.HOUSE_SRT, out / ("ep01" + names.HOUSE_SRT))
    assert common.delivered_file_missing(common.read_stamp(stem + common.STAMP_SUFFIX), v) is False


def test_an_extension_in_capitals_is_the_same_video(tmp_path, monkeypatch):
    v, stem = _deliver(tmp_path, monkeypatch, "ep01.MKV")
    assert generate._video_for(stem) == v
    assert publish_gate.verdict(stem, [], None)[-1] == publish_gate.NO_LENGTH
