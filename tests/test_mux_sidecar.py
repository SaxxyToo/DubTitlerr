"""OUTPUT_MODE=sidecar: publish the assembled subtitle beside the video, touch no video.

The mux stage is the only place the pipeline rewrites a media file. Sidecar mode ends the
pipeline one step earlier, so these tests pin the two things that make that safe:
the video's bytes/mtime never move, and the idempotency stamp records the delivery MODE so
switching back to mux re-muxes instead of reading the sidecar stamp as already done.
"""

import os
import subprocess
import sys

import pytest

from dubtitlerr.core import artifact_store, common, media_select
from dubtitlerr.pipeline import mux

SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello\n"


@pytest.fixture(autouse=True)
def _dubbed_show(monkeypatch):
    """Every episode here is a dub show; the English-original probe (ffprobe) has its own
    tests in test_mux_english_original.py (#307 fails closed on fake files, so left real
    these episodes would all skip as unclassifiable)."""
    monkeypatch.setattr(mux, "original_state", lambda stem, *, video=None: (media_select.ORIGINAL_DUBBED, ""))


def _video(tmp_path, name="ep01.mkv"):
    v = tmp_path / "Show" / name
    v.parent.mkdir(parents=True, exist_ok=True)
    v.write_bytes(b"video" * 1000)
    return str(v)


def _stamp(stem):
    return common.read_stamp(stem + mux.STAMP_SUFFIX)


def test_sidecar_mode_renames_artifact_and_never_touches_video(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + mux.SRT_SUFFIX, "w", encoding="utf-8") as f:
        f.write(SRT)
    before = os.stat(v)

    assert mux.process(v, apply=True) == "sidecar"

    # The artifact is published under the house name and the pipeline copy is gone.
    assert os.path.exists(stem + ".custom.srt")
    assert not os.path.exists(stem + mux.SRT_SUFFIX)
    # The video is byte-for-byte and timestamp-for-timestamp the same file.
    after = os.stat(v)
    assert (after.st_size, after.st_mtime) == (before.st_size, before.st_mtime)
    # The stamp records the delivery mode, so mux mode will not treat it as done.
    stamp = _stamp(stem)
    assert stamp["mode"] == "sidecar"
    assert common.stamp_mode(stamp) == "sidecar"
    assert mux.already_delivered(stamp, v, "sidecar")
    assert not mux.already_delivered(stamp, v, "mux")


def test_sidecar_mode_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + mux.SRT_SUFFIX, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"
    assert mux.process(v, apply=True) == "already-sidecar"


def test_sidecar_keeps_the_assembled_ass_extension(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + mux.ASS_SUFFIX, "w", encoding="utf-8") as f:
        f.write("[Script Info]\n")

    assert mux.process(v, apply=True) == "sidecar"

    # The merged artifact stays .ass: converting it to .srt would drop sign positioning.
    assert os.path.exists(stem + ".custom.ass")
    assert _stamp(stem)["stages"]["signs_merge"] is True


def test_sidecar_refuses_a_dialogue_only_fallback_after_a_signs_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + mux.SRT_SUFFIX, "w", encoding="utf-8") as f:
        f.write(SRT)
    common.write_stage(stem, "signs", "build-error", "boom")

    assert mux.process(v, apply=True) == "signs-regression-refused"
    assert not artifact_store.exists(stem, "done")


def test_dry_run_plans_without_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + mux.SRT_SUFFIX, "w", encoding="utf-8") as f:
        f.write(SRT)

    assert mux.process(v, apply=False) == "plan"
    assert os.path.exists(stem + mux.SRT_SUFFIX)
    assert not os.path.exists(stem + ".custom.srt")
    assert not artifact_store.exists(stem, "done")


def test_keep_all_subs_keeps_a_mislabeled_english_track():
    """KEEP_LANGS deletes tracks; MUX_KEEP_ALL_SUBS is the opt-out. Our own old Dubtitles
    track is still dropped so a re-mux replaces rather than duplicates it."""
    mislabeled = {"properties": {"language": "enm", "track_name": ""}}
    ours = {"properties": {"language": "eng", "track_name": mux.TRACK_NAME}}
    assert mux.keep_sub(mislabeled, {"eng", "en"}) is False  # upstream default
    mux.KEEP_ALL_SUBS = True
    try:
        assert mux.keep_sub(mislabeled, {"eng", "en"}) is True
        assert mux.keep_sub(ours, {"eng", "en"}) is False
    finally:
        mux.KEEP_ALL_SUBS = False


def test_build_cmd_keeps_the_mislabeled_track_when_asked(monkeypatch):
    info = {"tracks": [{"id": 2, "type": "subtitles", "properties": {"language": "enm", "track_name": ""}}]}
    _, dropped = mux.build_cmd(info, "ep.mkv", "ep.eng.dubtitles.ass", "out.mkv")
    assert dropped == ["sub:enm"]
    monkeypatch.setattr(mux, "KEEP_ALL_SUBS", True)
    cmd, dropped = mux.build_cmd(info, "ep.mkv", "ep.eng.dubtitles.ass", "out.mkv")
    assert dropped == []
    assert cmd[cmd.index("-s") + 1] == "2"


def test_sidecar_refuses_a_foreign_file_at_the_destination(tmp_path, monkeypatch):
    """A subtitle this pipeline did not write (a sourced dubtitle, say) is never renamed,
    hidden or replaced: the delivery refuses and leaves both files untouched."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)
    foreign = stem + ".custom.srt"
    with open(foreign, "w", encoding="utf-8") as f:
        f.write("somebody else's subtitle\n")

    assert mux.process(v, apply=True) == "refused"

    assert open(foreign, encoding="utf-8").read() == "somebody else's subtitle\n"
    assert not os.path.exists(foreign + ".bak")
    assert os.path.exists(src), "our assembled artifact stays for a later retry"
    assert not artifact_store.exists(stem, "done")
    assert common.read_stages(stem)["mux"]["outcome"] == "refused"


def test_sidecar_refuses_the_sourced_dub_en_suffix_as_a_target(tmp_path, monkeypatch):
    """Our delivery target is .eng.dubtitles.<ext>; .dub.en.<ext> belongs to sourced
    dubtitles and must never be written by us."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".dub.en")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)

    assert mux.process(v, apply=True) == "refused"
    assert not os.path.exists(stem + ".dub.en.srt")
    assert os.path.exists(src)
    assert not artifact_store.exists(stem, "done")
    assert common.read_stages(stem)["mux"]["outcome"] == "refused"


def test_sidecar_does_not_back_up_its_own_previous_output(tmp_path, monkeypatch):
    """A stale-VERSION stamp (the version-bump path) is still our own file: no .bak."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    with open(stem + mux.SRT_SUFFIX, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"

    # A version bump makes stamp_valid false but the stamp still describes this video.
    stamp = common.read_stamp(stem)
    assert stamp is not None
    stamp["text_version"] = 0
    artifact_store.put_json(stem, "done", stamp)
    with open(stem + mux.SRT_SUFFIX, "w", encoding="utf-8") as f:
        f.write("second run\n")

    assert mux.process(v, apply=True) == "sidecar"
    assert not os.path.exists(stem + ".custom.srt.bak")


def test_stamp_without_a_mode_reads_as_mux():
    """Every stamp written before OUTPUT_MODE existed meant an embedded track."""
    assert common.stamp_mode({"muxed": True}) == "mux"
    assert common.stamp_mode({}) == "mux"
    assert common.stamp_mode(None) == "mux"


def test_sidecar_skips_when_the_disk_is_low(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    monkeypatch.setattr(mux, "_free_bytes", lambda _path: 1)  # below MIN_FREE_GB margin
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)

    assert mux.process(v, apply=True) == "skip-no-room"
    assert os.path.exists(src), "our assembled artifact stays for a later pass"
    assert not os.path.exists(stem + ".custom.srt")
    assert not artifact_store.exists(stem, "done")


def test_sidecar_delivery_keeps_media_owner_and_group_writable_mode(tmp_path, monkeypatch):
    """With the default suffix the working file is swapped into the delivered name (#429);
    the delivered sidecar gets the video's owner and the group-writable SIDECAR_MODE."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)
    os.chmod(src, 0o600)
    chowns = []
    monkeypatch.setattr(mux.os, "chown", lambda path, uid, gid: chowns.append((path, uid, gid)))

    assert mux.process(v, apply=True) == "sidecar"
    st = os.stat(v)
    assert chowns and os.path.abspath(chowns[0][0]) == os.path.abspath(src)
    assert chowns[0][1] == (st.st_uid or mux.MEDIA_UID)
    assert chowns[0][2] == (st.st_gid or mux.MEDIA_GID)
    dest = stem + ".eng.dubtitles.srt"
    assert not os.path.exists(src)
    assert os.stat(dest).st_mode & 0o777 == common.SIDECAR_MODE


def test_sidecar_replace_failure_leaves_the_source_and_no_stamp(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    dest = stem + ".custom.srt"
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)
    real_replace = os.replace

    def failing_replace(a, b):
        if os.path.abspath(str(b)) == os.path.abspath(dest):
            raise OSError(28, "No space left on device")
        return real_replace(a, b)

    monkeypatch.setattr(mux.os, "replace", failing_replace)
    assert mux.process(v, apply=True) == "sidecar-write-failed"
    assert os.path.exists(src) and not os.path.exists(dest)
    assert not artifact_store.exists(stem, "done")
    assert common.read_stages(stem)["mux"]["outcome"] == "unwritable"


def test_sidecar_stamp_failure_rolls_the_rename_back(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    dest = stem + ".custom.srt"
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)

    def failing_stamp(*_a, **_k):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(mux, "write_stamp", failing_stamp)
    assert mux.process(v, apply=True) == "sidecar-write-failed"
    assert os.path.exists(src) and not os.path.exists(dest), "rollback restores our assembled artifact"
    assert not artifact_store.exists(stem, "done")
    assert common.read_stages(stem)["mux"]["outcome"] == "unwritable"


def test_a_changed_suffix_cannot_overwrite_an_unrelated_file(tmp_path, monkeypatch):
    """The stamp owns the FILE it delivered, not just the video: switching SIDECAR_SUFFIX
    must not let an old stamp authorize replacing whatever is at the new destination."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "original_state", lambda stem, *, video=None: (media_select.ORIGINAL_DUBBED, ""))
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".previous")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"

    stamp = common.read_stamp(stem)
    stamp["text_version"] = 0
    artifact_store.put_json(stem, "done", stamp)
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    dest = stem + ".custom.srt"
    with open(dest, "wb") as f:
        f.write(b"foreign")
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)

    assert mux.process(v, apply=True) == "refused"
    assert open(dest, "rb").read() == b"foreign"
    assert os.path.exists(src)
    assert common.read_stages(stem)["mux"]["outcome"] == "refused"


def test_the_same_suffix_still_replaces_its_own_delivery_with_a_matching_stamp(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "original_state", lambda stem, *, video=None: (media_select.ORIGINAL_DUBBED, ""))
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"
    dest = stem + ".custom.srt"
    first = open(dest, encoding="utf-8").read()

    stamp = common.read_stamp(stem)
    stamp["text_version"] = 0
    artifact_store.put_json(stem, "done", stamp)
    with open(src, "w", encoding="utf-8") as f:
        f.write("second delivery\n")

    assert mux.process(v, apply=True) == "sidecar"
    assert open(dest, encoding="utf-8").read() == "second delivery\n"
    assert open(dest, encoding="utf-8").read() != first


def test_an_old_stamp_without_output_identity_does_not_authorize_overwriting(tmp_path, monkeypatch):
    """Stamps written before output identity existed cannot claim a foreign destination."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "original_state", lambda stem, *, video=None: (media_select.ORIGINAL_DUBBED, ""))
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".custom")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    src = stem + mux.SRT_SUFFIX
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "sidecar"
    stamp = common.read_stamp(stem)
    stamp["text_version"] = 0
    stamp.pop("output", None)  # simulate an old-format stamp
    artifact_store.put_json(stem, "done", stamp)
    dest = stem + ".custom.srt"
    with open(dest, "wb") as f:
        f.write(b"foreign")
    with open(src, "w", encoding="utf-8") as f:
        f.write(SRT)
    assert mux.process(v, apply=True) == "refused"
    assert open(dest, "rb").read() == b"foreign"


def test_repeat_delivery_stamp_failure_restores_both_files(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", ".eng.dubtitles")
    video = _video(tmp_path)
    src = tmp_path / "Show" / ("ep01" + mux.SRT_SUFFIX)
    dest = tmp_path / "Show" / "ep01.eng.dubtitles.srt"
    dest.write_text(SRT)
    src.write_text(SRT.replace("Hello", "New"))

    def fail(*args, **kwargs):
        raise OSError("stamp failed")

    monkeypatch.setattr(mux, "write_stamp", fail)
    assert mux.process(video, apply=True) == "sidecar-write-failed"
    assert src.read_text() == SRT.replace("Hello", "New")
    assert dest.read_text() == SRT


def test_store_exception_restores_the_previous_delivery(tmp_path, monkeypatch):
    video = _video(tmp_path)
    src = tmp_path / "Show" / ("ep01" + mux.SRT_SUFFIX)
    dest = tmp_path / "Show" / "ep01.eng.dubtitles.srt"
    dest.write_text(SRT)
    src.write_text("replacement")

    def fail(*args, **kwargs):
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(mux, "write_stamp", fail)
    with pytest.raises(RuntimeError, match="store unavailable"):
        mux._publish_and_stamp(video, src, dest, "stamp", {})
    assert src.read_text() == "replacement" and dest.read_text() == SRT
    assert not list(dest.parent.glob("*.sidecar-rollback"))


@pytest.mark.parametrize("custom", [False, True])
def test_killed_publication_is_recovered_before_merge(tmp_path, monkeypatch, custom):
    import subprocess
    import sys

    video = _video(tmp_path)
    stem = os.path.splitext(video)[0]
    suffix = ".custom" if custom else ".eng.dubtitles"
    monkeypatch.setattr(mux, "SIDECAR_SUFFIX", suffix)
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    src = stem + mux.SRT_SUFFIX
    dest = stem + suffix + ".srt"
    for path, body in [(src, "replacement"), (dest, "previous")]:
        with open(path, "w") as f:
            f.write(body)
    script = """
import os, sys
from dubtitlerr.pipeline import mux
video, src, dest, suffix = sys.argv[1:]
mux.SIDECAR_SUFFIX = suffix
mux.write_stamp = lambda *a, **k: os._exit(71)
mux._publish_and_stamp(video, src, dest, os.path.splitext(video)[0] + mux.STAMP_SUFFIX, {})
"""
    assert subprocess.run([sys.executable, "-c", script, video, src, dest, suffix], timeout=15).returncode == 71
    assert os.path.isfile(src), "the next merge scan must still find a working file"
    assert mux.has_work(stem)
    assert open(src).read() == "replacement"
    assert open(dest).read() == "previous"
    assert not artifact_store.exists(stem, "sidecar-pending")
    assert not list((tmp_path / "Show").glob("*.sidecar-rollback"))


def test_identical_previous_stamp_cannot_consume_the_retry(tmp_path, monkeypatch):
    video = _video(tmp_path)
    stem = os.path.splitext(video)[0]
    src, dest = stem + mux.SRT_SUFFIX, stem + ".eng.dubtitles.srt"
    for path in (src, dest):
        with open(path, "w") as f:
            f.write(SRT)
    old = {"file": os.path.basename(dest), "size": os.path.getsize(dest), "sha256": mux._file_sha256(dest)}
    common.write_stamp(stem + mux.STAMP_SUFFIX, video, mode="sidecar", output=old)

    def fail(*args, **kwargs):
        raise OSError("stamp failed")

    monkeypatch.setattr(mux, "write_stamp", fail)
    with pytest.raises(OSError):
        mux._publish_and_stamp(video, src, dest, stem + mux.STAMP_SUFFIX, {})
    assert os.path.exists(src) and os.path.exists(dest)


def test_committed_swap_finishes_cleanup_before_delivered_skip(tmp_path, monkeypatch):
    video = _video(tmp_path)
    stem = os.path.splitext(video)[0]
    src, dest = stem + mux.SRT_SUFFIX, stem + ".eng.dubtitles.srt"
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    with open(src, "w") as f:
        f.write(SRT)
    real_unlink = os.unlink

    def interrupt(path, **kwargs):
        if path == src:
            raise KeyboardInterrupt
        real_unlink(path, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "unlink", interrupt)
        with pytest.raises(KeyboardInterrupt):
            mux.process(video, apply=True)
    assert not mux.delivered(stem), "send unfinished cleanup through --adopt"
    assert not mux.has_work(stem)
    assert mux.delivered(stem)
    assert not os.path.exists(src) and open(dest).read() == SRT
    assert not artifact_store.exists(stem, "sidecar-pending")


def test_pending_publication_preserves_later_manual_edit(tmp_path, monkeypatch):
    video = _video(tmp_path)
    stem = os.path.splitext(video)[0]
    dest = stem + ".eng.dubtitles.srt"
    src = stem + mux.SRT_SUFFIX
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    with open(src, "w") as f:
        f.write("assembled")

    def changed(*args, **kwargs):
        with open(dest, "w") as f:
            f.write("other edit")
        raise OSError("no stamp")

    monkeypatch.setattr(mux, "write_stamp", changed)
    assert mux.process(video, apply=True) == "sidecar-write-failed"
    assert mux.process(video, apply=True) == "recovery-pending"
    assert open(dest).read() == "other edit"
    assert open(src).read() == "assembled"
    assert artifact_store.exists(stem, "sidecar-pending")


def test_standalone_mux_respects_the_shells_claim(tmp_path):
    import subprocess
    import sys

    video = _video(tmp_path)
    code = """
import os, sys
from dubtitlerr.pipeline import mux
calls = []
mux.process = lambda video, apply: calls.append(video) or "already-sidecar"
mux.main(["--apply", sys.argv[1]])
assert calls == [sys.argv[1]]
"""
    result = subprocess.run(
        ["sh", "-c", 'exec 8<"$1"; flock -n 8 || exit 3; exec "$2" -c "$3" "$1"', "test", video, sys.executable, code],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_gate_revision_covers_raw_bytes_and_selected_format(tmp_path, monkeypatch, capsys):
    from dubtitlerr.pipeline import publish_gate

    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(mux, "OUTPUT_MODE", "sidecar")
    v = _video(tmp_path)
    stem = os.path.splitext(v)[0]
    work = tmp_path / "Show" / ("ep01" + mux.SRT_SUFFIX)
    raw = SRT.replace("Hello", "Hello.").replace("\n", "\r\n").encode("utf-8-sig")
    work.write_bytes(raw)
    assert publish_gate.main([stem, "--duration", "2", "--revision"]) == 0
    revision = capsys.readouterr().out.strip()
    assert revision
    monkeypatch.setenv("DT_GATE_REVISION", revision)
    work.write_bytes(raw.replace(b"Hello", b"Other"))
    assert mux.process(v, True) == "refused"
    assert not _stamp(stem)
    work.write_bytes(raw)
    ass = tmp_path / "Show" / ("ep01" + mux.ASS_SUFFIX)
    ass.write_bytes(raw)
    assert mux.process(v, True) == "refused"
    assert not _stamp(stem)
    ass.unlink()
    assert mux.process(v, True) == "sidecar"
    assert (tmp_path / "Show" / ("ep01" + mux.SIDECAR_SUFFIX + ".srt")).read_bytes() == raw


@pytest.mark.parametrize(
    "value, expected", [(None, "sidecar"), ("", "sidecar"), ("embed", "sidecar"), (" MUX ", "mux"), ("sidecar", "sidecar")]
)
def test_only_an_explicit_mux_rewrites_the_video(value, expected):
    """#534: unset, blank or unusable never means "rewrite my files"."""
    env = {k: v for k, v in os.environ.items() if k != "OUTPUT_MODE"}
    if value is not None:
        env["OUTPUT_MODE"] = value
    res = subprocess.run(
        [sys.executable, "-c", "from dubtitlerr.pipeline import mux; print(mux.OUTPUT_MODE)"],
        env=env,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.split()[-1] == expected


def test_every_place_that_names_the_default_agrees():
    from dubtitlerr.settings import settings_registry as reg

    assert reg.REGISTRY["OUTPUT_MODE"]["default"] == common.DEFAULT_OUTPUT_MODE == "sidecar"
