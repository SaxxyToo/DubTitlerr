"""Unit tests for common.py's dialogue-selection helpers (T1 hoist from repair.py):
is_dialogue_event(), dialogue_density_score(), and
dialogue_intervals(). The predicate/regexes are byte-identical to repair.py's
pre-refactor dialogue_intervals() -- these tests pin that selection logic with
synthetic pysubs2 fixtures (no media, no ffmpeg) plus a hermetic extraction-pipeline
test that monkeypatches eng_sub_streams/extract_sub the same way
tests/test_dub_signs_merge.py does for dsm.build().

Also covers the strip-at-mux/context-isolation additions: the
TRACK_NAME marker + stream_title()/is_our_track() helpers, eng_sub_streams()'s exclusion of our own
"Dubtitles" track, and the pipeline-version field on the .dubtitles.done stamp."""

import json
import os
import types

import pysubs2
import pytest

from dubtitlerr.core import common


def ev(text="hello", style="Default", start=0, end=1000, comment=False):
    return pysubs2.SSAEvent(text=text, style=style, start=start, end=end, type="Comment" if comment else "Dialogue")


def test_write_stage_merges_and_stamps_at(tmp_path, monkeypatch):
    """[S-6] write_stage(stem, "repair", "ok") then read_stages(stem) returns
    {"repair": {"outcome": "ok", "detail": "", "at": <float>}}; a second call for a
    different stage merges rather than overwrites the first."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    common.write_stage(stem, "repair", "ok")
    rec = common.read_stages(stem)
    assert rec["repair"]["outcome"] == "ok"
    assert rec["repair"].get("detail", "") == ""
    assert isinstance(rec["repair"]["at"], float)
    common.write_stage(stem, "signs", "ok", "no-signs")
    merged = common.read_stages(stem)
    assert merged["repair"]["outcome"] == "ok"
    assert merged["signs"]["outcome"] == "ok" and merged["signs"]["detail"] == "no-signs"


def test_write_stage_refuses_to_clobber_a_record_it_cannot_read(tmp_path, monkeypatch):
    """A corrupt `stages` payload used to be read as `{}` and then REWRITTEN, dropping every
    sibling record -- and failed_stage() then called the episode clean, which is a gate
    bypass: `repair: refused` exists to keep a raw-ASR srt out of a mux. The writer must
    raise and leave the row alone; readers keep failing open (they only ask whether a stage
    ran)."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    common.write_stage(stem, "repair", "refused", "prior repairs")
    common.write_stage(stem, "signs", "ok")
    common._store.put(stem, "stages", "{not json")  # a foreign/legacy writer, or a torn row

    with pytest.raises(common.StageStoreUnreadable):
        common.write_stage(stem, "mux", "ok")
    assert common._store.get(stem, "stages") == b"{not json", "the unreadable row must be left byte-identical"

    with pytest.raises(common.StageStoreUnreadable):
        common.clear_stage(stem, "repair")
    assert common._store.get(stem, "stages") == b"{not json"

    # the readers still fail open: a reader must never raise because a record is corrupt
    assert common.read_stages(stem) == {}
    assert common.failed_stage(stem) is None


def test_write_stage_refuses_a_non_object_record_too(tmp_path, monkeypatch):
    """JSON that is not an object (a list, a bare string) is the same hazard as a parse
    failure: the read-modify-write has nowhere to merge into."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep02")
    common._store.put(stem, "stages", "[1, 2]")
    with pytest.raises(common.StageStoreUnreadable):
        common.write_stage(stem, "mux", "ok")
    assert common._store.get_json(stem, "stages") == [1, 2]
    # absent is still plain "no records": the ordinary first write must not raise
    common.write_stage(str(tmp_path / "ep03"), "mux", "ok")
    assert common.read_stages(str(tmp_path / "ep03"))["mux"]["outcome"] == "ok"


def test_failed_stage_none_when_all_pass_else_first_offender(tmp_path, monkeypatch):
    """[S-6] common.failed_stage(stem) returns None when every recorded outcome is in
    {"ok", "no-reference", "no-video"}, and returns the first offending stage name
    otherwise."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    common.write_stage(stem, "repair", "ok")
    common.write_stage(stem, "signs", "no-reference")
    common.write_stage(stem, "mux", "no-video")
    assert common.failed_stage(stem) is None
    common.write_stage(stem, "signs", "build-error")
    assert common.failed_stage(stem) == "signs"


def test_failed_stage_reads_stages_in_pipeline_order_not_insertion_order(tmp_path, monkeypatch):
    """The docstring promised repair -> signs -> mux; the code iterated the sidecar in JSON
    insertion order, so a stale mux record written first hid a newer repair failure."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    common.write_stage(stem, "mux", "crashed")  # inserted first
    common.write_stage(stem, "signs", "build-error")
    common.write_stage(stem, "repair", "backend-unreachable")
    assert common.STAGE_ORDER == ("repair", "signs", "mux")
    assert common.failed_stage(stem) == "repair"


def test_failed_stage_checks_unknown_stage_keys_after_the_known_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    common.write_stage(stem, "extra", "crashed")
    assert common.failed_stage(stem) == "extra"
    common.write_stage(stem, "mux", "crashed")
    assert common.failed_stage(stem) == "mux"


def test_failed_stage_only_limits_the_stages_considered(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    common.write_stage(stem, "repair", "crashed")
    common.write_stage(stem, "signs", "ok")
    assert common.failed_stage(stem, only=("signs",)) is None
    assert common.failed_stage(stem, only=("repair",)) == "repair"
    assert common.failed_stage(stem, only=("signs", "repair")) == "repair"
    assert common.failed_stage(stem, only=()) is None
    assert common.failed_stage(stem) == "repair"  # one-argument form unchanged


def test_clear_stage_removes_only_the_named_keys(tmp_path, monkeypatch):
    from dubtitlerr.core import artifact_store

    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    common.write_stage(stem, "repair", "crashed")
    common.write_stage(stem, "signs", "build-error")
    common.write_stage(stem, "mux", "ok")
    common.clear_stage(stem, "repair", "signs")
    assert set(common.read_stages(stem)) == {"mux"}
    assert common.failed_stage(stem) is None
    assert not os.path.exists(stem + common.STAGES_SUFFIX), "stages must not live beside the media"
    assert artifact_store.exists(stem, "stages")


def test_clear_stage_is_a_no_op_for_a_missing_sidecar_or_key(tmp_path, monkeypatch):
    from dubtitlerr.core import artifact_store

    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    common.clear_stage(stem, "repair")  # nothing recorded: no error, no row created
    assert not artifact_store.exists(stem, "stages")
    common.write_stage(stem, "mux", "ok")
    before = common.read_stages(stem)
    common.clear_stage(stem, "repair", "signs")  # keys absent
    assert common.read_stages(stem) == before


def test_refused_is_a_recordable_outcome_and_counts_as_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(tmp_path / "ep01")
    assert "refused" in common.STAGE_OUTCOMES
    common.write_stage(stem, "repair", "refused", "prior repairs")
    assert common.failed_stage(stem) == "repair"


# --- atomic writes: a failed render must never destroy the previous good file ------------


def test_generate_atomic_write_is_the_common_helper():
    import sys

    sys.modules.setdefault("faster_whisper", types.SimpleNamespace(WhisperModel=object))
    from dubtitlerr.pipeline import generate

    assert generate._atomic_write is common.atomic_write


def test_atomic_write_failure_keeps_the_old_file_and_leaves_no_temp(tmp_path):
    target = tmp_path / "x.json"
    target.write_text("OLD")

    def render(f):
        f.write("half")
        raise RuntimeError("boom")

    try:
        common.atomic_write(str(target), render)
    except RuntimeError:
        pass
    assert target.read_text() == "OLD"
    assert os.listdir(tmp_path) == ["x.json"]


def test_atomic_write_applies_the_sidecar_mode(tmp_path):
    target = tmp_path / "x.json"
    common.atomic_write(str(target), lambda f: f.write("new"))
    assert os.stat(target).st_mode & 0o777 == common.SIDECAR_MODE


def test_atomic_write_bytes_writes_a_str_as_utf8_with_the_sidecar_mode(tmp_path):
    target = tmp_path / "b.bin"
    assert common.atomic_write_bytes(str(target), "h\u00e9llo") is True
    assert target.read_bytes() == "h\u00e9llo".encode("utf-8")
    assert os.stat(target).st_mode & 0o777 == common.SIDECAR_MODE


def test_atomic_write_mode_keep_reuses_the_bits_and_defaults_when_the_target_is_new(tmp_path):
    existing = tmp_path / "keep.json"
    existing.write_text("{}")
    os.chmod(existing, 0o640)

    common.atomic_write(str(existing), lambda f: f.write("x"), mode=common.MODE_KEEP)

    assert os.stat(existing).st_mode & 0o777 == 0o640, "a replace must not change who can read the glossary"
    fresh = tmp_path / "fresh.json"
    common.atomic_write(str(fresh), lambda f: f.write("x"), mode=common.MODE_KEEP)
    assert os.stat(fresh).st_mode & 0o777 == common.SIDECAR_MODE


def test_atomic_write_fsync_replaces_the_file_and_leaves_no_temp(tmp_path):
    target = tmp_path / "f.json"
    target.write_text("OLD")

    assert common.atomic_write(str(target), lambda f: f.write("NEW"), fsync=True) is True

    assert target.read_text() == "NEW"
    assert sorted(os.listdir(tmp_path)) == ["f.json"]


def test_atomic_write_quiet_returns_false_for_a_write_that_cannot_land(tmp_path):
    # The target is a directory, so the os.replace cannot land: a False the caller reports.
    target = tmp_path / "adir"
    target.mkdir()

    assert common.atomic_write(str(target), lambda f: f.write("x"), quiet=True) is False

    assert sorted(os.listdir(tmp_path)) == ["adir"], "the temp file must not survive"


def test_atomic_write_quiet_still_raises_on_a_bug_in_the_renderer(tmp_path):
    # A TypeError is a programming error, not a write that could not land. Returning False
    # would make a lost decisions.save verdict look like a disk problem.
    target = tmp_path / "x.json"

    with pytest.raises(TypeError):
        common.atomic_write(str(target), lambda f: f.write(object()), quiet=True)

    assert sorted(os.listdir(tmp_path)) == []


def test_write_stamp_failure_leaves_the_previous_stamp_identical(tmp_path, monkeypatch):
    from dubtitlerr.core import artifact_store

    video = tmp_path / "ep.mkv"
    video.write_bytes(b"x" * 10)
    stamp = str(tmp_path / "ep") + common.STAMP_SUFFIX
    common.write_stamp(stamp, str(video))
    before = common.read_stamp(stamp)

    def boom(*a, **k):
        raise RuntimeError("died mid-dump")

    monkeypatch.setattr(artifact_store.json, "dumps", boom)
    try:
        common.write_stamp(stamp, str(video), stages={"repair": True})
    except RuntimeError:
        pass
    assert common.read_stamp(stamp) == before
    assert not os.path.exists(stamp)


def test_write_stamp_writes_no_file_beside_the_media(tmp_path):
    """The `done` stamp is a store row (P39). The media tree carries the video and its
    subtitles only; a stamp file here would be the split-brain the cutover exists to stop."""
    from dubtitlerr.core import artifact_store

    video = tmp_path / "ep.mkv"
    video.write_bytes(b"x")
    common.write_stamp(str(tmp_path / "ep") + common.STAMP_SUFFIX, str(video))
    assert [n for n in os.listdir(tmp_path) if n.endswith(common.STAMP_SUFFIX)] == []
    assert artifact_store.exists(str(tmp_path / "ep"), "done")
    assert os.stat(artifact_store.store_path()).st_mode & 0o777 == 0o600


def test_stamp_reader_parity_store_row_vs_the_old_file_bytes(tmp_path):
    """The `done` decision must not change with the storage medium.

    Before P39 the stamp was a JSON file beside the video and callers ran
    ``stamp_valid`` on ``json.load`` of it. Now it is a store row and callers run the
    same predicate on ``read_stamp``. This feeds both readers the same document and
    asserts they decide identically for every state that matters: current, replaced
    (size or mtime), behind a tier, and produced by another decoder. A drift here would
    silently re-transcribe a library or skip a replaced episode.
    """
    from dubtitlerr.core import artifact_store

    video = tmp_path / "ep.mkv"
    video.write_bytes(b"x" * 100)
    st = os.stat(video)
    base = {
        "size": st.st_size,
        "mtime": st.st_mtime,
        "muxed": True,
        "transcribe_version": common.TRANSCRIBE_VERSION,
        "text_version": common.TEXT_VERSION,
        **common.decoder_stamp_identity(),
    }
    cases = {
        "current": base,
        "size mismatch": {**base, "size": st.st_size + 1},
        "mtime mismatch": {**base, "mtime": st.st_mtime - 10},
        "older text tier": {**base, "text_version": common.TEXT_VERSION - 1},
        "older transcribe tier": {**base, "transcribe_version": common.TRANSCRIBE_VERSION - 1},
        "other decoder": {**base, "asr_backend": "parity-other-backend"},
        "no decoder": {k: v for k, v in base.items() if k not in ("asr_backend", "asr_model")},
        "not muxed": {**base, "muxed": False},
    }
    stem = str(tmp_path / "ep")
    for name, doc in cases.items():
        old_file = tmp_path / f"{name}.json"
        old_file.write_text(json.dumps(doc))
        old = json.loads(old_file.read_text())  # exactly what the file reader returned
        artifact_store.put_json(stem, "done", doc)
        new = common.read_stamp(stem + common.STAMP_SUFFIX)
        assert common.stamp_valid(new, str(video)) == common.stamp_valid(old, str(video)), name
        assert common.stale_tiers(new, str(video)) == common.stale_tiers(old, str(video)), name


def test_stage_reader_parity_store_row_vs_the_old_file_bytes(tmp_path):
    """Same contract as the stamp parity test, for the ``stages`` records: a store row
    and the equivalent old ``.dubtitles.stages.json`` bytes yield the same
    read_stages/failed_stage decision."""
    from dubtitlerr.core import artifact_store

    doc = {"repair": {"outcome": "ok", "at": 1.0}, "signs": {"outcome": "build-error", "at": 2.0}}
    stem = str(tmp_path / "ep")
    old_file = tmp_path / "ep.dubtitles.stages.json"
    old_file.write_text(json.dumps(doc))
    old = json.loads(old_file.read_text())
    artifact_store.put_json(stem, "stages", doc)
    new = common.read_stages(stem)
    assert {k: {kk: vv for kk, vv in v.items() if kk != "at"} for k, v in new.items()} == {
        k: {kk: vv for kk, vv in v.items() if kk != "at"} for k, v in old.items()
    }
    assert common.failed_stage(stem) == "signs"


# --- is_dialogue_event() matrix ----------------------------------------------


def test_is_dialogue_event_accepts_plain_dialogue():
    assert common.is_dialogue_event(ev(text="Just talking.", style="Default"))


def test_is_dialogue_event_rejects_karaoke_tag():
    assert not common.is_dialogue_event(ev(text=r"{\k30}ka{\k30}ra{\k30}oke", style="Text"))


def test_is_dialogue_event_rejects_positioned_sign():
    assert not common.is_dialogue_event(ev(text=r"{\pos(100,200)}Sign text", style="Text"))


def test_is_dialogue_event_rejects_top_aligned_an_tag():
    assert not common.is_dialogue_event(ev(text=r"{\an8}Top text", style="Default"))


def test_is_dialogue_event_accepts_an2_bottom_center():
    # \an2 (bottom-center, the default alignment) is deliberately excluded from the
    # POSITIONED character class -- a normal dialogue line tagged \an2 is still dialogue.
    assert common.is_dialogue_event(ev(text=r"{\an2}Normal position text", style="Default"))


def test_is_dialogue_event_rejects_sign_style():
    assert not common.is_dialogue_event(ev(text="plain text, no override tags", style="Sign"))


def test_is_dialogue_event_rejects_song_style():
    assert not common.is_dialogue_event(ev(text="la la la", style="Song"))


def test_is_dialogue_event_rejects_warning_style():
    assert not common.is_dialogue_event(ev(text="junk row", style="Warning"))


def test_is_dialogue_event_rejects_comment():
    assert not common.is_dialogue_event(ev(text="Just talking.", style="Default", comment=True))


def test_is_dialogue_event_rejects_tag_only_empty_text():
    # override tags with no visible text left after stripping -> empty plaintext, not a
    # dialogue cue, even though neither KARAOKE/POSITIONED nor an excluded style fired.
    assert not common.is_dialogue_event(ev(text=r"{\i1}{\i0}", style="Default"))


# --- dialogue_density_score() -------------------------------------------------


def test_dialogue_density_score_empty_list():
    assert common.dialogue_density_score([]) == (0, 0.0)


def test_dialogue_density_score_all_comments():
    events = [ev(text="hidden", comment=True), ev(text="also hidden", comment=True)]
    assert common.dialogue_density_score(events) == (0, 0.0)


def test_dialogue_density_score_mixed_track():
    events = [
        ev(text="Line one.", style="Default"),
        ev(text="Line two.", style="Default"),
        ev(text="Line three.", style="Default"),
        ev(text="sign one", style="Sign"),
        ev(text="sign two", style="Sign"),
        ev(text="skipped", comment=True),
    ]
    count, share = common.dialogue_density_score(events)
    assert count == 3
    assert share == 3 / 5  # comment excluded from the denominator


def test_dialogue_density_score_signs_only_track_scores_low():
    events = [ev(text="sign", style="Sign"), ev(text=r"{\k30}song", style="Text")]
    count, share = common.dialogue_density_score(events)
    assert count == 0
    assert share == 0.0


# --- dialogue_event_count() / dialogue_intervals() extraction pipeline -------


def _fake_extract_from(subfile):
    def fake_extract(video, idx, out_path):
        subfile.save(out_path)
        return True

    return fake_extract


def test_dialogue_intervals_explicit_stream_indices_filters_and_sorts(monkeypatch):
    sub0 = pysubs2.SSAFile()
    sub0.events = [
        ev(text="Second dialogue line.", style="Default", start=5000, end=6000),
        ev(text=r"{\k20}karaoke stuff", style="Text", start=0, end=1000),
    ]
    sub1 = pysubs2.SSAFile()
    sub1.events = [ev(text="First dialogue line.", style="Default", start=1000, end=2000)]

    def fake_extract(video, idx, out_path):
        (sub0 if idx == 0 else sub1).save(out_path)
        return True

    monkeypatch.setattr(common, "extract_sub", fake_extract)
    ivals = common.dialogue_intervals("fake-video.mkv", stream_indices=[0, 1])

    assert ivals == [
        (1.0, 2.0, "First dialogue line."),
        (5.0, 6.0, "Second dialogue line."),
    ]


def test_dialogue_intervals_skips_stream_on_extraction_failure(monkeypatch):
    sub1 = pysubs2.SSAFile()
    sub1.events = [ev(text="Only line.", style="Default", start=0, end=1000)]

    def fake_extract_writing(video, idx, out_path):
        if idx == 0:
            return False
        sub1.save(out_path)
        return True

    monkeypatch.setattr(common, "extract_sub", fake_extract_writing)
    assert common.dialogue_intervals("fake-video.mkv", stream_indices=[0, 1]) == [(0.0, 1.0, "Only line.")]


def test_dialogue_intervals_skips_unparseable_stream(monkeypatch):
    def fake_extract(video, idx, out_path):
        with open(out_path, "wb") as f:
            f.write(b"\x00\x01not a subtitle file")
        return True

    monkeypatch.setattr(common, "extract_sub", fake_extract)
    assert common.dialogue_intervals("fake-video.mkv", stream_indices=[0]) == []


def test_dialogue_intervals_default_none_uses_eng_sub_streams(monkeypatch):
    """stream_indices=None must reproduce repair.py's pre-refactor all-stream behavior:
    resolve streams via eng_sub_streams(video, SUB_LANGS), scan each, merge + sort."""
    sub = pysubs2.SSAFile()
    sub.events = [ev(text="Only line.", style="Default", start=2000, end=3000)]

    seen_langs = []

    def fake_eng_sub_streams(video, langs):
        seen_langs.append(langs)
        return [3]

    def fake_extract(video, idx, out_path):
        assert idx == 3
        sub.save(out_path)
        return True

    monkeypatch.setattr(common, "eng_sub_streams", fake_eng_sub_streams)
    monkeypatch.setattr(common, "extract_sub", fake_extract)

    assert common.dialogue_intervals("fake-video.mkv") == [(2.0, 3.0, "Only line.")]
    assert seen_langs == [common.SUB_LANGS]


# --- strip-at-mux: TRACK_NAME marker + stream_title()/is_our_track() ---------


def test_track_name_and_version_constants():
    """The canonical marker for our own generated track (mux.py sets it as the mkv
    track name; every context reader excludes it) plus the stamp version constants."""
    assert common.TRACK_NAME == "Dubtitles"
    assert common.STYLE_NAME == "Dubtitles"
    assert common.TRANSCRIBE_VERSION >= 1
    assert common.TEXT_VERSION >= 1
    assert common.GRANDFATHER_VERSION == 1


def test_stream_title_reads_and_strips_tag():
    assert common.stream_title({"tags": {"title": "Dubtitles"}}) == "Dubtitles"
    assert common.stream_title({"tags": {"title": "  Dubtitles  "}}) == "Dubtitles"


def test_stream_title_missing_or_null_tags_is_empty_string():
    assert common.stream_title({}) == ""
    assert common.stream_title({"tags": None}) == ""
    assert common.stream_title({"tags": {"title": None}}) == ""


def test_is_our_track_matches_the_marker_and_tolerates_padding_and_none():
    """One predicate for both shapes: ffprobe's tags.title and mkvmerge's
    properties.track_name. If these two ever disagreed, a track could be excluded from
    context but KEPT at mux -- a silent duplicate."""
    assert common.is_our_track(common.TRACK_NAME)
    assert common.is_our_track("  " + common.TRACK_NAME + "  ")
    assert not common.is_our_track(None)
    assert not common.is_our_track("")
    assert not common.is_our_track("English (Fansub)")


# --- eng_sub_streams(): never return our own Dubtitles track ------------------


def _fake_ffprobe(streams):
    """Stand in for common.subprocess so eng_sub_streams() sees a canned ffprobe -of json
    payload; records the argv so the test can assert the query itself asks for the title."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(stdout=json.dumps({"streams": streams}), returncode=0)

    return types.SimpleNamespace(run=run, DEVNULL=-3, calls=calls)


def _sub(index, lang="eng", codec="ass", title=None):
    tags = {"language": lang}
    if title is not None:
        tags["title"] = title
    return {"index": index, "codec_name": codec, "tags": tags}


def test_eng_sub_streams_ffprobe_query_requests_the_title_tag(monkeypatch):
    """The title filter is only meaningful if ffprobe is asked for stream_tags=title --
    without it every stream comes back title-less and the exclusion silently no-ops."""
    fake = _fake_ffprobe([])
    monkeypatch.setattr(common, "subprocess", fake)
    common.eng_sub_streams("fake.mkv", {"eng"})
    entries = fake.calls[0][fake.calls[0].index("-show_entries") + 1]
    assert "title" in entries.split(":")[-1]


def test_eng_sub_streams_excludes_our_own_dubtitles_track(monkeypatch):
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(2, title="English (Fansub)"),
                _sub(3, title=common.TRACK_NAME),
            ]
        ),
    )
    assert common.eng_sub_streams("fake.mkv", {"eng"}) == [2]


def test_eng_sub_streams_excludes_dubtitles_track_with_padded_title(monkeypatch):
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(3, title="  Dubtitles  "),
            ]
        ),
    )
    assert common.eng_sub_streams("fake.mkv", {"eng"}) == []


def test_eng_sub_streams_keeps_untitled_english_tracks(monkeypatch):
    """A genuine fansub track usually has no title tag at all -- the exclusion must not
    swallow it (a missing title is not our marker)."""
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(2), _sub(4, codec="ssa")]))
    assert common.eng_sub_streams("fake.mkv", {"eng"}) == [2, 4]


def test_eng_sub_streams_returns_empty_when_only_track_is_the_dubtitle(monkeypatch):
    """No fallback: an episode whose only English sub is our own old output yields no
    reference at all, so the pipeline runs reference-free rather than reading itself."""
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(2, title=common.TRACK_NAME)]))
    assert common.eng_sub_streams("fake.mkv", {"eng"}) == []


# --- pipeline-version stamp ---------------------------------------------------


def test_write_stamp_records_the_pipeline_version(tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, str(v))
    assert common.read_stamp(sp)["version"] == common.TEXT_VERSION


def test_stamp_valid_rejects_a_stamp_from_an_older_pipeline_version(tmp_path, monkeypatch):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, str(v))
    stamp = common.read_stamp(sp)
    monkeypatch.setattr(common, "TEXT_VERSION", common.TEXT_VERSION + 1)
    assert not common.stamp_valid(stamp, str(v))  # stale output -> regenerate in place


def test_stamp_valid_accepts_a_stamp_at_the_current_version(tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, str(v))
    assert common.stamp_valid(common.read_stamp(sp), str(v))


def test_stamp_valid_grandfathers_a_versionless_stamp(tmp_path):
    """A stamp written before this feature has no "version" key; it counts as
    GRANDFATHER_VERSION in BOTH tiers, so it is current only while both tiers still sit
    at GRANDFATHER_VERSION. They no longer do (4/5), so such a stamp is stale -- which
    is correct: it predates every output-changing fix v2 through v5."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    st = v.stat()
    old = {"size": st.st_size, "mtime": st.st_mtime, "muxed": True}
    both_at_grandfather = (
        common.TRANSCRIBE_VERSION == common.GRANDFATHER_VERSION and common.TEXT_VERSION == common.GRANDFATHER_VERSION
    )
    assert common.stamp_valid(old, str(v)) is both_at_grandfather


def test_stamp_valid_rejects_a_versionless_stamp_after_a_version_bump(tmp_path, monkeypatch):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    st = v.stat()
    old = {"size": st.st_size, "mtime": st.st_mtime, "muxed": True}
    monkeypatch.setattr(common, "TEXT_VERSION", common.GRANDFATHER_VERSION + 1)
    assert not common.stamp_valid(old, str(v))


def test_stamp_valid_tolerates_a_string_version(tmp_path):
    """A hand-edited/JSON-round-tripped stamp can carry "1" instead of 1. Comparing str
    to int raises TypeError, and this check runs OUTSIDE mux.process()'s try -- one bad
    sidecar would abort the whole sweep."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    st = v.stat()
    assert common.stamp_valid(
        {
            "size": st.st_size,
            "mtime": st.st_mtime,
            "muxed": True,
            "version": str(common.TEXT_VERSION),
            **common.decoder_stamp_identity(),
        },
        str(v),
    )


def test_stamp_valid_rejects_an_uninterpretable_version(tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    st = v.stat()
    for bad in ("abc", None, [1]):
        assert not common.stamp_valid({"size": st.st_size, "mtime": st.st_mtime, "muxed": True, "version": bad}, str(v))


# --- stale_version_stamp(): "this file, and its sidecars, are last version's output" ---


def _stamp_for(video, version):
    st = os.stat(video)
    return {
        "size": st.st_size,
        "mtime": st.st_mtime,
        "muxed": True,
        "version": version,
        **common.decoder_stamp_identity(),
    }


def test_stale_version_stamp_true_for_our_own_older_output(tmp_path, monkeypatch):
    v = str(tmp_path / "ep.mkv")
    open(v, "wb").write(b"x" * 100)
    stamp = _stamp_for(v, common.TEXT_VERSION)
    monkeypatch.setattr(common, "TEXT_VERSION", common.TEXT_VERSION + 1)
    assert common.stale_version_stamp(stamp, v)


def test_stale_version_stamp_false_for_current_version(tmp_path):
    v = str(tmp_path / "ep.mkv")
    open(v, "wb").write(b"x" * 100)
    assert not common.stale_version_stamp(_stamp_for(v, common.TEXT_VERSION), v)


def test_stale_version_stamp_false_when_the_file_no_longer_matches(tmp_path, monkeypatch):
    """A replaced download is NOT "our old output" -- the stamp describes a different file,
    so nothing beside it can be attributed to a superseded pipeline run."""
    v = str(tmp_path / "ep.mkv")
    open(v, "wb").write(b"x" * 100)
    stamp = _stamp_for(v, common.TEXT_VERSION)
    open(v, "wb").write(b"y" * 250)
    monkeypatch.setattr(common, "TEXT_VERSION", common.TEXT_VERSION + 1)
    assert not common.stale_version_stamp(stamp, v)


def test_stale_version_stamp_false_for_no_stamp(tmp_path):
    v = str(tmp_path / "ep.mkv")
    open(v, "wb").write(b"x" * 100)
    assert not common.stale_version_stamp(None, v)


# --- signs_sub_streams(): prefer a dedicated signs/songs track ----------------
#
# 39 of the library's 79 releases ship more than one English ASS track, and the
# same signs are typeset in each of them. Merging all of them rendered every
# sign two or three times, offset by a few pixels. Nearly every such release
# names its signs track: "Signs & Songs", "S&S", "Signs/Songs", "English[Signs]",
# "Songs + Signs", or just "Forced" (a forced track is signs plus foreign-dialogue
# captions). When one exists, it is the release's own curated signs list and the
# only track we should lift from. Releases that name nothing usefully
# ("inid4c + SFX" / "Some-Stuff+SFX") keep the old per-event scan of every track.


def test_signs_streams_prefers_the_dedicated_signs_track(monkeypatch):
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(2, title="Dialogue English English"),
                _sub(3, title="Signs & Songs English Forced English Forced"),
            ]
        ),
    )
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [3]


def test_a_text_forced_track_is_the_signs_source_only_when_the_release_has_no_ass(monkeypatch):
    """#414: streaming rips ship SubRip/WebVTT only, so their forced track was never read."""
    text_only = [_sub(2, codec="subrip", title="Dub (SDH)"), _sub(3, codec="subrip", title="Forced")]
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe(text_only))
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [3]
    assert common.signs_track_dedicated("fake.mkv", {"eng"}) is True
    assert common.signs_track_is_text("fake.mkv", {"eng"}) is True
    # a text DIALOGUE track alone is never read: plain text cannot tell its signs from its lines
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(2, codec="subrip", title="English")]))
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == []
    # any ASS track keeps the historic plan, and the text track is ignored
    mixed = [_sub(2, codec="ass", title="English"), _sub(3, codec="subrip", title="Forced")]
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe(mixed))
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [2]
    assert common.signs_track_is_text("fake.mkv", {"eng"}) is False
    # text tracks never become repair/dialogue context
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe(text_only))
    assert common.eng_sub_streams("fake.mkv", {"eng"}) == []


def test_signs_track_dedicated_says_whether_a_track_names_itself_as_the_signs_track(monkeypatch):
    # dub_signs_merge classifies a mixed dialogue+signs track more strictly than a curated
    # signs track, so it has to know which of the two signs_sub_streams() handed it.
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(2, title="Dialogue"), _sub(3, title="Signs & Songs")]))
    assert common.signs_track_dedicated("fake.mkv", {"eng"}) is True
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(2, title="Full Subtitles [Kaizoku]")]))
    assert common.signs_track_dedicated("fake.mkv", {"eng"}) is False
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([]))
    assert common.signs_track_dedicated("fake.mkv", {"eng"}) is False


def test_the_alignment_tag_class_has_no_stray_space():
    # "[134567 89]" also matched a literal "\\an " -- harmless, but a typo in the one regex two modules share.
    assert not common.POSITIONED.search(r"{\an }x")
    assert all(common.POSITIONED.search(rf"{{\an{n}}}x") for n in (1, 3, 4, 5, 6, 7, 8, 9))
    assert not common.POSITIONED.search(r"{\an2}x")


def test_signs_streams_recognises_the_abbreviated_and_slashed_spellings(monkeypatch):
    for title in (
        "S&S English English",
        "Signs/Songs [smol] English Forced",
        "English[Signs]",
        "Songs + Signs",
        "Signs and Songs(Hydes)",
    ):
        monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(2, title="Full Subtitles"), _sub(3, title=title)]))
        assert common.signs_sub_streams("fake.mkv", {"eng"}) == [3], title


def test_signs_streams_treats_a_forced_track_as_signs(monkeypatch):
    """Releases that ship ['Forced', ''] use the forced track for signs."""
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(2, title="Forced"), _sub(3, title="")]))
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [2]


def test_signs_streams_picks_only_one_when_a_release_ships_rival_signs_tracks(monkeypatch):
    """DAN DA DAN carries two groups' signs tracks. They are alternate typesettings
    of the SAME signs -- taking both is the double-render this fix exists to stop."""
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(2, title="English [MALD] (CR Modified) English English"),
                _sub(5, title="English Signs/Songs [MALD] English Forced"),
                _sub(6, title="English Signs/Songs [CR] English Forced"),
            ]
        ),
    )
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [5]


def test_signs_streams_falls_back_to_every_track_when_none_is_named(monkeypatch):
    """No signs-ish title -> keep the historic behaviour: scan them all and classify
    per event, which is how releases with one mixed dialogue+signs track work."""
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(2, title="inid4c + SFX"), _sub(3, title="Some-Stuff+SFX")]))
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [2, 3]


def test_signs_streams_never_returns_our_own_dubtitles_track(monkeypatch):
    """Our own output is titled "Dubtitles" and would match nothing signs-ish, but it
    must not become the fallback either -- that re-lifts last version's signs."""
    monkeypatch.setattr(common, "subprocess", _fake_ffprobe([_sub(3, title=common.TRACK_NAME)]))
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == []


def test_signs_streams_does_not_mistake_a_third_party_dubtitles_track_for_ours(monkeypatch):
    """Cowboy Bebop ships 'Dubtitles(Kaveman/Hydes)' -- a fansub, not our exact marker."""
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(2, title="Dubtitles(Kaveman/Hydes)"),
                _sub(3, title="Signs and Songs(Hydes)"),
            ]
        ),
    )
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [3]


# --- shared LLM client: one backend switch for every stage --------------------
#
# repair.py owned the only ollama/llamacpp dispatch, so glossary_verify.py could not be
# pointed at anything but Ollama -- which meant the pipeline could not run entirely on
# one model. Both stages now go through common.llm_chat().
#
# The llama.cpp path posts to /v1/chat/completions (NOT /completion, which applies no
# chat template -- a templated instruct model returns nothing but newlines through it)
# and must pass chat_template_kwargs.enable_thinking=false: with the template applied but
# thinking on, this fork spends its whole budget on reasoning_content and returns an
# empty message.


def _capture_post(monkeypatch, reply):
    seen = {}

    def fake(url, body, timeout=120):
        seen["url"], seen["body"] = url, body
        return reply

    monkeypatch.setattr(common, "_post_json", fake)
    return seen


def test_llm_chat_llamacpp_applies_the_template_and_disables_thinking(monkeypatch):
    seen = _capture_post(monkeypatch, {"choices": [{"message": {"content": " Answer "}}]})
    out = common.llm_chat("PROMPT", backend="llamacpp", llamacpp_url="http://host:8090/v1/chat/completions", model="qwen3.5:4b")
    assert seen["url"] == "http://host:8090/v1/chat/completions"
    assert seen["body"]["messages"] == [{"role": "user", "content": "PROMPT"}]
    assert seen["body"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert seen["body"]["temperature"] == 0
    # llama-swap routes BY model id and 404s a model-less request; a single-model
    # llama.cpp server ignores the field.
    assert seen["body"]["model"] == "qwen3.5:4b"
    assert out == "Answer"


def test_llm_chat_llamacpp_without_a_configured_model_keeps_the_single_server_shape(monkeypatch):
    """No model configured means nothing to route by: keep the previous body, never send null."""
    seen = _capture_post(monkeypatch, {"choices": [{"message": {"content": "x"}}]})
    common.llm_chat("P", backend="llamacpp", llamacpp_url="http://h/v1/chat/completions")
    assert "model" not in seen["body"]


def test_llm_chat_llamacpp_routes_through_a_multimodel_proxy_over_a_real_socket():
    """llama-swap answers a model-less request with 404 "no model id could be identified";
    with the configured model the same call is a 200. This is the wire contract the
    restoration/glossary stages depend on (they all go through llm_chat)."""
    from fake_servers import FakeServer, chat_reply

    def reply(req):
        if not req["body"].get("model"):
            return 404, {"error": "no model id could be identified"}
        return 200, chat_reply(" Restored line. ")

    srv = FakeServer(reply)
    try:
        out = common.llm_chat("PROMPT", backend="llamacpp", llamacpp_url=srv.url, model="qwen3.5:4b")
        assert out == "Restored line."
        assert srv.requests[0]["body"]["model"] == "qwen3.5:4b"
    finally:
        srv.close()


def test_llm_chat_llamacpp_honours_max_tokens(monkeypatch):
    """Repair needs ~80 tokens for one line; adjudication returns a JSON object and needs
    far more. A shared 80-token cap would truncate every adjudication into invalid JSON."""
    seen = _capture_post(monkeypatch, {"choices": [{"message": {"content": "x"}}]})
    common.llm_chat("P", backend="llamacpp", llamacpp_url="http://h/v1/chat/completions", max_tokens=512)
    assert seen["body"]["max_tokens"] == 512


def test_llm_chat_ollama_keeps_its_original_request_shape(monkeypatch):
    seen = _capture_post(monkeypatch, {"response": " Answer "})
    out = common.llm_chat("PROMPT", backend="ollama", ollama_url="http://o/api/generate", model="qwen3:8b")
    assert seen["body"] == {
        "model": "qwen3:8b",
        "prompt": "PROMPT",
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_predict": 1024},
    }
    assert out == "Answer"


def test_llm_chat_returns_empty_string_on_transport_failure(monkeypatch):
    """Callers treat "" as "no answer". Raising here would abort a whole show mid-sweep."""

    def boom(url, body, timeout=120):
        raise OSError("connection refused")

    monkeypatch.setattr(common, "_post_json", boom)
    assert common.llm_chat("P", backend="ollama", ollama_url="http://o", model="m") == ""


def test_llm_chat_returns_empty_when_the_model_only_thought(monkeypatch):
    """Empty content with reasoning_content populated means thinking was not disabled.
    It must read as "no answer", never as text to use."""
    _capture_post(monkeypatch, {"choices": [{"message": {"content": "", "reasoning_content": "hmm"}}]})
    assert common.llm_chat("P", backend="llamacpp", llamacpp_url="http://h") == ""


def test_llm_chat_can_return_the_full_multi_line_reply(monkeypatch):
    """Repair wants only the first line (a subtitle is one line); adjudication returns a
    multi-line JSON object and must not be truncated to its opening brace."""
    _capture_post(monkeypatch, {"choices": [{"message": {"content": '{\n "a": 1\n}'}}]})
    out = common.llm_chat("P", backend="llamacpp", llamacpp_url="http://h", first_line=False)
    assert out == '{\n "a": 1\n}'


# --- stage-execution record in the stamp (2026-08-22) ---------------------------------


def test_old_stamp_without_stages_is_still_valid(tmp_path):
    """A stamp written before `stages` existed must stay valid: if stamp_valid rejected it,
    every episode in the library would read as unprocessed and be fully re-transcribed.
    (The model identity is a DIFFERENT key with the opposite rule -- see the P12 section:
    a stamp that cannot say which decoder produced it is stale on purpose.)"""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 10)
    st = os.stat(v)
    old = {
        "size": st.st_size,
        "mtime": st.st_mtime,
        "muxed": True,
        "version": common.TEXT_VERSION,
        **common.decoder_stamp_identity(),
    }
    assert common.stamp_valid(old, str(v)) is True


def test_stamp_records_which_stages_ran(tmp_path):
    """`.dubtitles.done` said an episode was done, not what "done" meant. An episode where
    repair never ran was indistinguishable from one where it ran and found nothing --
    merge_pass.sh has no `set -e` and checks no exit status, so a stage that died still
    reached MUX and still stamped."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 10)
    p = str(tmp_path / "ep.dubtitles.done")
    common.write_stamp(p, str(v), stages={"repair": False, "signs_merge": True, "punctuation": True})
    d = common.read_stamp(p)
    assert d["stages"]["repair"] is False
    assert d["stages"]["signs_merge"] is True
    assert d["version"] == common.TEXT_VERSION  # everything else unchanged


def test_stages_is_optional_and_omitted_when_absent(tmp_path):
    """Callers that do not know what ran must not claim they do."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 10)
    p = str(tmp_path / "ep.dubtitles.done")
    common.write_stamp(p, str(v))
    d = common.read_stamp(p)
    assert "stages" not in d
    assert common.stamp_valid(d, str(v)) is True


# --- two-tier idempotency (spec v5-two-tier-idempotency, S-1) ------------------


def _tier_stamp(tmp_path, **extra):
    """A stamp that matches its video exactly, so the tier read is what's under test.

    Carries TODAY's decoder identity: these tests are about the version tiers, and a stamp
    without one is stale for a different reason (see the P12 section below)."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    st = v.stat()
    stamp = {"size": st.st_size, "mtime": st.st_mtime, "muxed": True, **common.decoder_stamp_identity()}
    stamp.update(extra)
    return stamp, str(v)


def test_a_legacy_stamp_reads_both_tiers_from_its_single_version(tmp_path):
    """All 813 live stamps predate tiers. A stamp carrying only `version` must read as
    both tiers equal to it and must not raise -- if a legacy stamp stopped parsing, the
    whole library would read as unprocessed and be fully re-transcribed."""
    stamp, video = _tier_stamp(tmp_path, version=4)
    assert common.stale_tiers(stamp, video) == {"text"}


def test_adoption_constants_do_not_retranscribe_the_library():
    """TRANSCRIBE_VERSION adopts at 4, not 8: the 576 live v4 stamps are transcribe-fresh
    and only text-stale, so they migrate at watch-gated pace. Setting both to 8 would
    re-transcribe them all -- roughly two GPU-days for a bookkeeping change. Asserted on
    the real constants so that mistake cannot land quietly. TEXT_VERSION rises with every
    text-tier change (23 = source tracks resampled into the video's coordinate space;
    22 = the caption lane; 21 = the dangling-tail guard; 20 = source-line merge through 0.9 s;
    19 = split/merge fixes;
    18 = syntax-aware line breaks + gap chaining + end trim;
    17 = measured-pause splits + leading-silence start trim + pronoun
    caps; 16 = the word-span sanity guard; 15 = the cue-flow style guards;
    14 = the replaced-line guard reaching short
    lines; 13 = the replaced-line refusal; 12 = the repair-gate churn fix; 11 = the
    declared-coordinate-space fix); TRANSCRIBE_VERSION must NOT follow it.

    Updating TEXT_VERSION here is expected and is what this test is for -- the assertion
    that matters is the one below it, which must stay at 4 through every text bump."""
    assert common.TRANSCRIBE_VERSION == 4
    assert common.TEXT_VERSION == 23


def test_a_v2_stamp_is_stale_in_both_tiers(tmp_path):
    """The 236 episodes still at v2 were decoded by an older pipeline: both tiers behind."""
    stamp, video = _tier_stamp(tmp_path, version=2)
    assert common.stale_tiers(stamp, video) == {"transcribe", "text"}


def test_bumping_text_alone_never_marks_the_transcribe_tier(tmp_path, monkeypatch):
    """The whole point of the split: a text-only change must not reach the GPU."""
    stamp, video = _tier_stamp(tmp_path, transcribe_version=common.TRANSCRIBE_VERSION, text_version=common.TEXT_VERSION)
    monkeypatch.setattr(common, "TEXT_VERSION", common.TEXT_VERSION + 1)
    assert common.stale_tiers(stamp, video) == {"text"}


def test_bumping_transcribe_marks_both_tiers(tmp_path, monkeypatch):
    """New words invalidate everything derived from them."""
    stamp, video = _tier_stamp(tmp_path, transcribe_version=common.TRANSCRIBE_VERSION, text_version=common.TEXT_VERSION)
    monkeypatch.setattr(common, "TRANSCRIBE_VERSION", common.TRANSCRIBE_VERSION + 1)
    assert common.stale_tiers(stamp, video) == {"transcribe", "text"}


def test_a_stamp_describing_another_file_is_stale_in_both_tiers(tmp_path):
    """size/mtime mismatch outranks the tier read: this stamp is not about this video."""
    stamp, video = _tier_stamp(tmp_path, transcribe_version=common.TRANSCRIBE_VERSION, text_version=common.TEXT_VERSION)
    stamp["size"] = stamp["size"] + 1
    assert common.stale_tiers(stamp, video) == {"transcribe", "text"}


def test_a_corrupt_tier_value_is_stale_not_an_exception(tmp_path):
    """A hand-edited stamp must not abort a sweep over hundreds of episodes."""
    stamp, video = _tier_stamp(tmp_path, transcribe_version="four", text_version=None)
    assert common.stale_tiers(stamp, video) == {"transcribe", "text"}


def test_stamp_valid_is_exactly_nothing_stale(tmp_path):
    """stamp_valid keeps its meaning -- everything current -- so no caller changes."""
    stamp, video = _tier_stamp(tmp_path, transcribe_version=common.TRANSCRIBE_VERSION, text_version=common.TEXT_VERSION)
    assert common.stamp_valid(stamp, video)
    assert not common.stale_tiers(stamp, video)


def test_write_stamp_still_records_a_legacy_version_key(tmp_path):
    """An older build of the pipeline, and scripts/migrate_write_v1_stamps.py, read
    `version`. Dropping it would make every new stamp read as pre-versioning
    (GRANDFATHER_VERSION=1) to them, i.e. stale, i.e. a full re-transcribe."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, str(v))
    doc = common.read_stamp(sp)
    assert doc["transcribe_version"] == common.TRANSCRIBE_VERSION
    assert doc["text_version"] == common.TEXT_VERSION
    assert doc["version"] == common.TEXT_VERSION


def test_heartbeat_merges_rather_than_replaces(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "HEARTBEAT_PATH", str(tmp_path / "heartbeat.json"))
    common.heartbeat(last_sweep_start=1.0, considered=5)
    common.heartbeat(last_sweep_end=2.0)  # a second writer, later, different fields

    hb = common.read_heartbeat()

    assert hb["last_sweep_start"] == 1.0, "the first writer's field must survive the second write"
    assert hb["considered"] == 5
    assert hb["last_sweep_end"] == 2.0


def test_heartbeat_write_is_atomic_no_tmp_file_left_behind(tmp_path, monkeypatch):
    path = tmp_path / "heartbeat.json"
    monkeypatch.setattr(common, "HEARTBEAT_PATH", str(path))
    common.heartbeat(last_sweep_start=1.0)

    assert path.exists()
    assert list(tmp_path.glob("*.tmp")) == [], "the mkstemp temp file must be replaced, not left behind"


# --- model-aware staleness (P12) ------------------------------------------------
#
# The stamp recorded the CODE tiers only. The ASR model is a decoder input those tiers
# cannot see: FMA:B's 34 episodes (Nov-10, turbo-class) stamp 4/11 transcribe-fresh while
# the library's model was switched to whisper-large-v3-subs, so nothing would ever redo
# them. These tests pin the record, the comparison, and the grandfather decision.


def _clear_decoder_env(monkeypatch):
    """No decoder variable inherited from the test host -- every test states its own."""
    for name in ("ASR_BACKEND", "ASR_MODEL", "WHISPER_MODEL"):
        monkeypatch.delenv(name, raising=False)


def test_write_stamp_records_the_asr_model_and_backend(tmp_path, monkeypatch):
    """The stamp must say WHICH decoder produced it, in the same vocabulary the reader
    compares against: the endpoint backend decodes with ASR_MODEL, the local one with
    WHISPER_MODEL -- two different variables, so the backend has to be recorded too."""
    _clear_decoder_env(monkeypatch)
    monkeypatch.setenv("ASR_BACKEND", "endpoint")
    monkeypatch.setenv("ASR_MODEL", "whisper-large-v3-subs")
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))

    common.write_stamp(sp, str(v))

    doc = common.read_stamp(sp)
    assert doc["asr_backend"] == "endpoint"
    assert doc["asr_model"] == "whisper-large-v3-subs"


def test_a_stamp_from_the_current_model_stays_fresh(tmp_path, monkeypatch):
    """Guardrail: an episode transcribed by the model running today must never be redone."""
    _clear_decoder_env(monkeypatch)
    monkeypatch.setenv("ASR_BACKEND", "local")
    monkeypatch.setenv("WHISPER_MODEL", "large-v3-turbo")
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, str(v))

    assert common.stamp_valid(common.read_stamp(sp), str(v))
    assert common.stale_tiers(common.read_stamp(sp), str(v)) == set()


def test_a_model_change_marks_both_tiers_stale(tmp_path, monkeypatch):
    """A different decoder invalidates the words AND everything derived from them -- the
    same shape as a TRANSCRIBE_VERSION bump, without bumping it."""
    _clear_decoder_env(monkeypatch)
    monkeypatch.setenv("ASR_BACKEND", "local")
    monkeypatch.setenv("WHISPER_MODEL", "large-v3-turbo")
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, str(v))
    stamp = common.read_stamp(sp)

    monkeypatch.setenv("WHISPER_MODEL", "whisper-large-v3-subs")

    assert common.stale_tiers(stamp, str(v)) == {"transcribe", "text"}
    assert not common.stamp_valid(stamp, str(v))


def test_and_back_again_is_fresh_again(tmp_path, monkeypatch):
    """The comparison is against the RECORDED identity, not a one-way ratchet: an operator
    who reverts the model finds the episodes that model produced already done."""
    _clear_decoder_env(monkeypatch)
    monkeypatch.setenv("ASR_BACKEND", "local")
    monkeypatch.setenv("WHISPER_MODEL", "large-v3-turbo")
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, str(v))
    stamp = common.read_stamp(sp)
    monkeypatch.setenv("WHISPER_MODEL", "whisper-large-v3-subs")
    assert not common.stamp_valid(stamp, str(v))

    monkeypatch.setenv("WHISPER_MODEL", "large-v3-turbo")

    assert common.stamp_valid(stamp, str(v))


def test_a_stamp_with_no_model_field_is_stale_in_both_tiers(tmp_path, monkeypatch):
    """GRANDFATHER DECISION: a stamp with no `asr_model` is the pre-large-v3 population --
    exactly the gap this change exists to close -- so it reads STALE, never "unknown, so
    assume fine". It is not a burst: gen_loop only walks the watch queue, so these migrate
    at watch-gated pace like the v4/4 text-stale stamps."""
    _clear_decoder_env(monkeypatch)
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    st = v.stat()
    old = {
        "size": st.st_size,
        "mtime": st.st_mtime,
        "muxed": True,
        "version": common.TEXT_VERSION,
        "transcribe_version": common.TRANSCRIBE_VERSION,
        "text_version": common.TEXT_VERSION,
    }
    assert common.stale_tiers(old, str(v)) == {"transcribe", "text"}


def test_a_stamp_with_a_model_but_no_backend_is_stale(tmp_path, monkeypatch):
    """A half-recorded identity is not evidence: both halves are compared, and a missing
    one cannot match."""
    _clear_decoder_env(monkeypatch)
    monkeypatch.setenv("ASR_BACKEND", "local")
    monkeypatch.setenv("WHISPER_MODEL", "large-v3-turbo")
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    st = v.stat()
    stamp = {
        "size": st.st_size,
        "mtime": st.st_mtime,
        "muxed": True,
        "transcribe_version": common.TRANSCRIBE_VERSION,
        "text_version": common.TEXT_VERSION,
        "asr_model": "large-v3-turbo",
    }
    assert "transcribe" in common.stale_tiers(stamp, str(v))


def test_a_backend_switch_with_the_same_model_name_is_stale(tmp_path, monkeypatch):
    """local and endpoint are different decoders even when the model name is spelled the
    same (a llama-swap server can serve the very same weights), so the backend is part of
    the identity."""
    _clear_decoder_env(monkeypatch)
    monkeypatch.setenv("ASR_BACKEND", "local")
    monkeypatch.setenv("WHISPER_MODEL", "large-v3-turbo")
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, str(v))
    stamp = common.read_stamp(sp)

    monkeypatch.setenv("ASR_BACKEND", "endpoint")
    monkeypatch.setenv("ASR_MODEL", "large-v3-turbo")

    assert common.stale_tiers(stamp, str(v)) == {"transcribe", "text"}


def test_decoder_stamp_identity_reads_the_variable_the_active_backend_uses(monkeypatch):
    """Endpoint installs decode with ASR_MODEL; local installs with WHISPER_MODEL. Reading
    the wrong one would compare a model name the stamp never records."""
    _clear_decoder_env(monkeypatch)
    monkeypatch.setenv("ASR_BACKEND", "endpoint")
    monkeypatch.setenv("ASR_MODEL", "openai/whisper-1")
    monkeypatch.setenv("WHISPER_MODEL", "large-v3-turbo")
    assert common.decoder_stamp_identity() == {"asr_backend": "endpoint", "asr_model": "openai/whisper-1"}

    monkeypatch.setenv("ASR_BACKEND", "local")
    assert common.decoder_stamp_identity() == {"asr_backend": "local", "asr_model": "large-v3-turbo"}


# --- zxx (no linguistic content) signs tracks ---------------------------------
# The correct tag for a curated signs/songs track is zxx, which is intentionally outside
# SUB_LANGS. When no in-scope track names itself as signs, that track is the release's own
# typesetting and must be read; a real out-of-scope language (spa/ger) must not be.


def test_signs_streams_reads_a_zxx_named_signs_track_when_no_in_scope_track_is_named(monkeypatch):
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(3, lang="eng", title="Dialogue [GSK_kun]"),
                _sub(4, lang="zxx", title="Signs/Songs [GSK_kun]"),
            ]
        ),
    )
    assert common.signs_sub_streams("fake.mkv", {"eng", "en", "und"}) == [4]
    assert common.signs_track_dedicated("fake.mkv", {"eng", "en", "und"}) is True


def test_signs_streams_prefers_an_in_scope_named_track_over_zxx(monkeypatch):
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(3, lang="eng", title="Signs & Songs"),
                _sub(4, lang="zxx", title="Signs/Songs"),
            ]
        ),
    )
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [3]


def test_signs_streams_never_uses_another_real_language_as_signs(monkeypatch):
    # Chainsaw Man ships a Spanish signs track next to its English one; if the English
    # track is a plain dialogue script, the fallback must read that, never the Spanish.
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(4, lang="eng", title="Full Subtitles [GJM]"),
                _sub(8, lang="spa", title="Signs/Songs (LA) [One Fansub]"),
            ]
        ),
    )
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [4]
    assert common.signs_track_dedicated("fake.mkv", {"eng"}) is False


def test_signs_streams_ignores_an_untitled_zxx_track(monkeypatch):
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe(
            [
                _sub(3, lang="eng", title="Dialogue"),
                _sub(4, lang="zxx", title="Honorifics"),
            ]
        ),
    )
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [3]
    assert common.signs_track_dedicated("fake.mkv", {"eng"}) is False


def test_signs_fallback_skips_a_dub_caption_track(monkeypatch):
    """#479: with no named signs track, every in-scope track is scanned -- except dub captions."""
    monkeypatch.setattr(
        common,
        "subprocess",
        _fake_ffprobe([_sub(3, lang="eng", title="English (SDH)"), _sub(4, lang="eng", title="Full Subtitles")]),
    )
    assert common.signs_sub_streams("fake.mkv", {"eng"}) == [4]
