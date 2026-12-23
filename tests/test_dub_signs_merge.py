"""Unit tests for dub_signs_merge.py: keep_event() classifier + build() layer ordering."""

import os
from types import SimpleNamespace

import pysubs2
import pytest

from dubtitlerr.core import common
from dubtitlerr.pipeline import dialogue_style
from dubtitlerr.pipeline import dub_signs_merge as dsm


@pytest.fixture(autouse=True)
def _signs_merge_on(monkeypatch):
    """These tests exercise the merge itself, which SIGNS_MERGE turns on (default off, #425)."""
    monkeypatch.setenv("SIGNS_MERGE", "1")


def ev(text="hello", style="Default"):
    return pysubs2.SSAEvent(text=text, style=style)


# --- keep_event() matrix -----------------------------------------------------


def test_keep_event_drops_plain_dialogue():
    assert not dsm.keep_event(ev(text="Just talking.", style="Main"))


def test_keep_event_keeps_karaoke():
    # neutral style ("Text") so only the \k tag drives the keep decision
    assert dsm.keep_event(ev(text=r"{\k30}ka{\k30}ra{\k30}o{\k30}ke", style="Text"))


def test_keep_event_keeps_positioned():
    # neutral style ("Text") so only the \pos tag drives the keep decision
    assert dsm.keep_event(ev(text=r"{\pos(100,200)}Sign text", style="Text"))


def test_keep_event_keeps_drawing_p1():
    assert dsm.keep_event(ev(text=r"{\p1}m 0 0 l 100 0 100 100 0 100{\p0}", style="Text"))


def test_keep_event_keeps_drawing_clip():
    assert dsm.keep_event(ev(text=r"{\clip(0,0,100,100)}clipped sign", style="Text"))


def test_keep_event_keeps_animated_transform():
    assert dsm.keep_event(ev(text=r"{\t(0,500,\fscx120\fscy120)}growing sign", style="Text"))


def test_keep_event_keeps_animated_fade():
    assert dsm.keep_event(ev(text=r"{\fade(255,0,0,0,500,1000,1500)}fading sign", style="Text"))


def test_keep_event_keeps_the_fansub_translation_style():
    # Reversed 2026-09-02: a "Song Translation" style used to be dropped on the
    # assumption whisper's transcribed lyrics would replace it, which only holds if the
    # dub re-sings the song in English. On a Japanese-sung opening nothing replaces it, and
    # what lands instead is hallucination -- so the fansub's own translation is kept now,
    # and build() drops the whisper cards over that span instead (see _song_spans tests).
    assert dsm.keep_event(ev(text=r"{\k30}some{\k30}translated{\k30}lyrics", style="Song Translation"))


def test_keep_event_keeps_song_family_kanji_and_english_siblings():
    # Real style names from SAO's own wiki: the Romaji sibling already matched KEEP_STYLE's
    # "romaji", but Kanji/Japanese/English siblings matched nothing and fell through to
    # "assume dialogue, drop" -- half of each song's on-screen text silently missing.
    assert dsm.keep_event(ev(text="karaoke text", style="Opening-Kanji-L1"))
    assert dsm.keep_event(ev(text="karaoke text", style="ED1-Japanese"))
    assert dsm.keep_event(ev(text="karaoke text", style="ED1-English"))


def test_keep_event_song_family_beats_weak_drop_guess():
    # "ED1-Default" isn't a real observed style name, but it exercises the same precedence
    # bug WEAK_DROP_STYLE's "default" guess caused elsewhere: an unambiguous song-family
    # prefix must win over a style-name guess, the same way an unambiguous tag already does.
    assert dsm.keep_event(ev(text="plain lyric, no tags", style="ED1-Default"))


def test_keep_event_keeps_positioned_sign_even_on_a_style_named_default():
    # Real bug, MARRIAGETOXIN S01E01: the release's OWN signs/songs track uses "Default"
    # as its style name (many groups do -- it isn't reserved for dialogue). DROP_STYLE's
    # generic dialogue-name guess ("default") used to fire unconditionally and drop the
    # event before its \pos tag was ever checked -- 15 of 16 real signs in that episode
    # all silently vanished. A style-name GUESS must yield to an unambiguous tag signal.
    assert dsm.keep_event(ev(text=r"{\pos(100,200)}Sign text", style="Default"))


def test_keep_event_still_drops_untagged_plain_text_on_a_weak_drop_style():
    # The residual, ACCEPTED gap: with no tag signal at all, an ambiguous style name still
    # falls back to "assume dialogue" -- there is nothing else to disambiguate it on.
    assert not dsm.keep_event(ev(text="Just a caption, no tags.", style="Default"))


# --- layer ordering in build() -----------------------------------------------


def test_layer_ordering_dub_below_signs(tmp_path, monkeypatch):
    base = pysubs2.SSAFile()
    base.styles["Sign"] = pysubs2.SSAStyle()
    base.styles["Song"] = pysubs2.SSAStyle()

    sign_low = pysubs2.SSAEvent(start=0, end=1000, style="Sign", text="low sign", layer=0)
    sign_high = pysubs2.SSAEvent(start=0, end=1000, style="Song", text="high sign", layer=1)
    base.events = [sign_low, sign_high]

    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nDub line\n\n",
        encoding="utf-8",
    )

    def fake_signs_sub_streams(video, langs):
        return [0]

    def fake_extract(video, idx, out_path):
        base.save(out_path)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", fake_signs_sub_streams)
    monkeypatch.setattr(dsm, "extract", fake_extract)

    out_ass = str(tmp_path / "out.ass")
    status, signs, dub = dsm.build("fake-video.mkv", str(dub_srt), out_ass)

    assert status == "ok"
    result = pysubs2.load(out_ass)

    dub_events = [e for e in result.events if e.style == "Dubtitles"]
    sign_events = [e for e in result.events if e.style != "Dubtitles"]

    assert dub_events, "expected at least one Dubtitles event"
    assert all(e.layer == 0 for e in dub_events)
    assert all(e.layer >= 1 for e in sign_events)

    # relative order between the two signs (originally layer 0 and layer 1) is preserved
    low_after = next(e for e in sign_events if e.plaintext.strip() == "low sign")
    high_after = next(e for e in sign_events if e.plaintext.strip() == "high sign")
    assert low_after.layer == 1
    assert high_after.layer == 2
    assert low_after.layer < high_after.layer


def test_source_tracks_are_resampled_into_the_video_space(tmp_path, monkeypatch):
    """A signs track authored at 1920x1080 merged into a 720p video must land where the
    typesetter put it: 720p (D5), not 1.5x off with the header still claiming 1080."""
    base = pysubs2.SSAFile()
    base.info["PlayResX"], base.info["PlayResY"] = "1920", "1080"
    base.styles["Sign"] = pysubs2.SSAStyle(fontsize=80)
    base.events = [pysubs2.SSAEvent(start=0, end=1000, style="Sign", text=r"{\pos(960,930)\fs80}sign", layer=0)]
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nDub line\n\n", encoding="utf-8")

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out_path: base.save(out_path) or True)
    monkeypatch.setattr(dsm, "video_size", lambda video: (1280, 720))

    out_ass = str(tmp_path / "out.ass")
    status, _signs, _dub = dsm.build("fake-video.mkv", str(dub_srt), out_ass)
    assert status == "ok"

    result = pysubs2.load(out_ass)
    assert (result.info["PlayResX"], result.info["PlayResY"]) == ("1280", "720")
    sign = next(e for e in result.events if e.style != "Dubtitles")
    assert r"\pos(640,620)" in sign.text  # 960,930 at 1920x1080 -> 720p
    assert r"\fs53.3" in sign.text
    # the dialogue style is sized for the video's space, not the track's
    assert result.styles["Dubtitles"].fontsize == int(dialogue_style.metrics(720)["fontsize"])


def test_no_probe_falls_back_to_the_declared_space(tmp_path, monkeypatch):
    """ffprobe cannot always answer: then nothing is resampled and the base track's space is
    the script's, exactly as before."""
    base = pysubs2.SSAFile()
    base.info["PlayResX"], base.info["PlayResY"] = "1920", "1080"
    base.styles["Sign"] = pysubs2.SSAStyle(fontsize=80)
    base.events = [pysubs2.SSAEvent(start=0, end=1000, style="Sign", text=r"{\pos(960,930)}sign", layer=0)]
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nDub line\n\n", encoding="utf-8")

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out_path: base.save(out_path) or True)
    monkeypatch.setattr(dsm, "video_size", lambda video: None)

    out_ass = str(tmp_path / "out.ass")
    assert dsm.build("fake-video.mkv", str(dub_srt), out_ass)[0] == "ok"
    result = pysubs2.load(out_ass)
    assert (result.info["PlayResX"], result.info["PlayResY"]) == ("1920", "1080")
    assert r"\pos(960,930)" in next(e for e in result.events if e.style != "Dubtitles").text


# --- V2 C10: chown failures are logged, not silently swallowed -------------------------


def test_process_one_logs_chown_failure_instead_of_swallowing(tmp_path, monkeypatch, capsys):
    srt = str(tmp_path / ("ep" + dsm.SUFFIX))
    open(srt, "w").close()
    monkeypatch.setattr(dsm, "find_video", lambda stem: str(tmp_path / "ep.mkv"))
    # build() now writes to a temp path that process_one installs; the stub must write it too
    monkeypatch.setattr(dsm, "build", lambda video, srt, out_ass: open(out_ass, "w").close() or ("ok", 0, 1))

    def _boom(*a, **kw):
        raise OSError("Operation not permitted")

    monkeypatch.setattr(dsm.os, "chown", _boom)

    assert dsm.process_one(srt) == "merged"  # chown failure must not abort the episode
    assert "chown failed for" in capsys.readouterr().out


# --- [S-6] process_one() writes a matching stage record on every return path --


def test_process_one_no_video_writes_matching_stage_record(tmp_path, monkeypatch):
    common.OUTPUT_ROOT = ""
    srt = str(tmp_path / ("ep" + dsm.SUFFIX))
    open(srt, "w").close()
    stem = srt[: -len(dsm.SUFFIX)]
    monkeypatch.setattr(dsm, "find_video", lambda s: None)

    assert dsm.process_one(srt) == "no-video"
    assert common.read_stages(stem)["signs"]["outcome"] == "no-video"


def test_process_one_build_error_writes_matching_stage_record(tmp_path, monkeypatch):
    common.OUTPUT_ROOT = ""
    srt = str(tmp_path / ("ep" + dsm.SUFFIX))
    open(srt, "w").close()
    stem = srt[: -len(dsm.SUFFIX)]
    monkeypatch.setattr(dsm, "find_video", lambda s: str(tmp_path / "ep.mkv"))

    def boom(video, dub_srt, out_ass):
        raise RuntimeError("forced build error")

    monkeypatch.setattr(dsm, "build", boom)

    assert dsm.process_one(srt) == "build-error"
    assert common.read_stages(stem)["signs"]["outcome"] == "build-error"


def test_process_one_no_signs_writes_ok_stage_record(tmp_path, monkeypatch):
    """A genuinely signs-free episode is a PASS, not a failure -- recorded as "ok" with
    detail "no-signs" so the mux signs-regression guard (S-8) never confuses it with a
    real build failure."""
    common.OUTPUT_ROOT = ""
    srt = str(tmp_path / ("ep" + dsm.SUFFIX))
    open(srt, "w").close()
    stem = srt[: -len(dsm.SUFFIX)]
    monkeypatch.setattr(dsm, "find_video", lambda s: str(tmp_path / "ep.mkv"))
    monkeypatch.setattr(dsm, "build", lambda video, dub_srt, out_ass: ("no-signs", 0, 0))

    assert dsm.process_one(srt) == "no-signs"
    rec = common.read_stages(stem)["signs"]
    assert rec["outcome"] == "ok"
    assert rec["detail"] == "no-signs"


# --- a failed build must not leave an .ass behind (mux prefers it; merge_pass.sh trusts it) ---


def _signs_setup(tmp_path, monkeypatch, writer):
    """srt + stubbed video; `writer(path)` is what the stubbed build() writes to the path it
    is handed (whatever that is), returning build()'s tuple."""
    common.OUTPUT_ROOT = ""
    srt = str(tmp_path / ("ep" + dsm.SUFFIX))
    open(srt, "w").close()
    stem = srt[: -len(dsm.SUFFIX)]
    monkeypatch.setattr(dsm, "find_video", lambda s: str(tmp_path / "ep.mkv"))
    monkeypatch.setattr(dsm, "build", lambda video, dub_srt, out_ass: writer(out_ass))
    return srt, stem, stem + ".eng.dubtitles.ass.work"


def _write_ass(path, text="[Script Info]\nbad\n"):
    with open(path, "w") as f:
        f.write(text)


def test_zero_dub_lines_leaves_no_ass_behind(tmp_path, monkeypatch):
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, lambda p: _write_ass(p) or ("ok", 3, 0))
    assert dsm.process_one(srt) == "empty"
    assert common.read_stages(stem)["signs"]["outcome"] == "build-error"
    assert not os.path.exists(ass), "an .ass from a failed build would be trusted by merge_pass.sh"
    assert os.path.exists(srt), "the srt must stay so the next pass retries"


def test_save_fail_leaves_no_ass_behind(tmp_path, monkeypatch):
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, lambda p: _write_ass(p, "") or ("save-fail", 3, 5))
    assert dsm.process_one(srt) == "save-fail"
    assert not os.path.exists(ass)


def test_build_exception_after_a_partial_write_leaves_no_ass_behind(tmp_path, monkeypatch):
    def writer(p):
        _write_ass(p)
        raise RuntimeError("died mid-save")

    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, writer)
    assert dsm.process_one(srt) == "build-error"
    assert not os.path.exists(ass)


def test_failed_build_keeps_an_ass_from_an_earlier_good_build(tmp_path, monkeypatch):
    """Choice for E: build writes to a temp name and only replaces the .ass on success, so
    a failed re-build can neither leave a bad .ass nor destroy a good earlier one."""
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, lambda p: _write_ass(p, "BAD") or ("ok", 3, 0))
    _write_ass(ass, "GOOD")
    assert dsm.process_one(srt) == "empty"
    assert open(ass).read() == "GOOD"


def test_successful_build_installs_the_ass_and_leaves_no_temp_file(tmp_path, monkeypatch):
    """Guard: the happy path still ends with the .ass in place."""
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, lambda p: _write_ass(p, "NEW") or ("ok", 3, 4))
    monkeypatch.setattr(dsm.os, "chown", lambda *a, **k: None)
    assert dsm.process_one(srt) == "merged"
    assert open(ass).read() == "NEW"
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".part")]
    assert not os.path.exists(srt)


def test_every_english_stream_failing_to_extract_is_a_build_error_not_no_signs(tmp_path, monkeypatch):
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nDub line\n\n", encoding="utf-8")
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0, 1])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: False)
    res = dsm.build("fake.mkv", str(dub_srt), str(tmp_path / "out.ass"))
    assert res == ("extract-failed", 0, 0)


def test_no_english_streams_at_all_is_still_no_signs(tmp_path, monkeypatch):
    """Guard: a genuinely signs-free episode stays a pass."""
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nDub line\n\n", encoding="utf-8")
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [])
    assert dsm.build("fake.mkv", str(dub_srt), str(tmp_path / "out.ass")) == ("no-signs", 0, 0)


def test_extract_failed_is_recorded_as_build_error_with_that_detail(tmp_path, monkeypatch):
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, lambda p: ("extract-failed", 0, 0))
    assert dsm.process_one(srt) == "extract-failed"
    rec = common.read_stages(stem)["signs"]
    assert (rec["outcome"], rec["detail"]) == ("build-error", "extract-failed")


# --- the REAL build() with a '.part' output path (nothing stubbed but stream discovery) ---


def _real_build_setup(tmp_path, monkeypatch):
    """A one-sign source track and a two-cue dub srt; only stream discovery/extraction is faked,
    so build() runs for real all the way to pysubs2's save."""
    common.OUTPUT_ROOT = ""
    srt = tmp_path / ("ep" + dsm.SUFFIX)
    srt.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nDub one\n\n2\n00:00:02,000 --> 00:00:03,000\nDub two\n\n",
        encoding="utf-8",
    )
    track = pysubs2.SSAFile()
    track.styles["Default"] = pysubs2.SSAStyle()
    track.append(pysubs2.SSAEvent(start=5000, end=6000, text=r"{\pos(100,100)}a sign", style="Default"))

    def fake_extract(video, idx, out_path):
        track.save(out_path)  # ".ass" name -> real file
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", fake_extract)
    monkeypatch.setattr(dsm, "find_video", lambda stem: str(tmp_path / "ep.mkv"))
    monkeypatch.setattr(dsm.os, "chown", lambda *a, **k: None)
    return str(srt)


def test_real_build_saves_to_a_part_path(tmp_path, monkeypatch):
    srt = _real_build_setup(tmp_path, monkeypatch)
    part = str(tmp_path / "ep.eng.dubtitles.ass.work.part")
    status, signs, dub = dsm.build("fake.mkv", srt, part)
    assert (status, signs) == ("ok", 1) and dub == 2
    assert os.path.getsize(part) > 0
    loaded = pysubs2.load(part, format_="ass")
    assert len(loaded.events) == 3


def test_process_one_with_the_real_build_installs_the_ass(tmp_path, monkeypatch):
    srt = _real_build_setup(tmp_path, monkeypatch)
    stem = srt[: -len(dsm.SUFFIX)]
    assert dsm.process_one(srt) == "merged"
    ass = stem + ".eng.dubtitles.ass.work"
    assert os.path.getsize(ass) > 0
    assert not os.path.exists(ass + ".part")
    assert not os.path.exists(srt)
    assert common.read_stages(stem)["signs"]["outcome"] == "ok"


# --- V2 Phase D: diagnostic logging (D1/D3/D4/D5) ----------------------------


def _two_track_build(tmp_path, monkeypatch, track0, track1):
    """Common scaffold: two fake source tracks (SSAFile objects), one dub line."""
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nDub line\n\n",
        encoding="utf-8",
    )

    def fake_signs_sub_streams(video, langs):
        return [0, 1]

    tracks = {0: track0, 1: track1}

    def fake_extract(video, idx, out_path):
        tracks[idx].save(out_path)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", fake_signs_sub_streams)
    monkeypatch.setattr(dsm, "extract", fake_extract)

    out_ass = str(tmp_path / "out.ass")
    status, signs, dub = dsm.build("fake-video.mkv", str(dub_srt), out_ass)
    return status, signs, dub, out_ass


def _sign_track(style_name="Sign", fontname="Arial", fontsize=40.0, text="a sign"):
    t = pysubs2.SSAFile()
    st = pysubs2.SSAStyle()
    st.fontname = fontname
    st.fontsize = fontsize
    t.styles[style_name] = st
    t.events = [pysubs2.SSAEvent(start=0, end=1000, style=style_name, text=r"{\pos(100,200)}" + text)]
    return t


def test_style_conflict_logged_when_font_or_size_differ(tmp_path, monkeypatch, capsys):
    track0 = _sign_track(fontname="Arial", fontsize=40.0, text="first")
    track1 = _sign_track(fontname="Verdana", fontsize=50.0, text="second")

    status, *_ = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    out = capsys.readouterr().out
    assert "style conflict: 'Sign' — font/size differ, using first definition" in out


def test_style_no_conflict_logged_when_identical(tmp_path, monkeypatch, capsys):
    track0 = _sign_track(fontname="Arial", fontsize=40.0, text="first")
    track1 = _sign_track(fontname="Arial", fontsize=40.0, text="second")

    status, *_ = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    assert "style conflict" not in capsys.readouterr().out


def test_style_conflict_keeps_first_definition(tmp_path, monkeypatch):
    track0 = _sign_track(fontname="Arial", fontsize=40.0, text="first")
    track1 = _sign_track(fontname="Verdana", fontsize=50.0, text="second")

    status, _signs, _dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    result = pysubs2.load(out_ass)
    assert result.styles["Sign"].fontname == "Arial"  # first definition wins (unchanged)
    assert result.styles["Sign"].fontsize == 40.0


def test_wrapstyle_difference_logged(tmp_path, monkeypatch, capsys):
    track0 = _sign_track(text="first")
    track0.info["WrapStyle"] = "0"
    track1 = _sign_track(text="second")
    track1.info["WrapStyle"] = "2"

    status, *_ = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    assert "WrapStyle differs: base=0 track=2 — using base" in capsys.readouterr().out


def test_wrapstyle_no_log_when_same(tmp_path, monkeypatch, capsys):
    track0 = _sign_track(text="first")
    track0.info["WrapStyle"] = "1"
    track1 = _sign_track(text="second")
    track1.info["WrapStyle"] = "1"

    status, *_ = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    assert "WrapStyle differs" not in capsys.readouterr().out


def test_scaled_border_and_shadow_forced_yes(tmp_path, monkeypatch):
    track0 = _sign_track(text="first")
    track0.info["ScaledBorderAndShadow"] = "no"  # source disagrees; must be overridden
    track1 = _sign_track(text="second")

    status, _signs, _dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    result = pysubs2.load(out_ass)
    assert result.info.get("ScaledBorderAndShadow") == "yes"


def test_resolution_mismatch_warns_without_dropping_events(tmp_path, monkeypatch, capsys):
    track0 = _sign_track(text="first")
    track0.info["PlayResX"] = "1280"
    track0.info["PlayResY"] = "720"
    track1 = _sign_track(text="second")
    track1.info["PlayResX"] = "1920"
    track1.info["PlayResY"] = "1080"

    status, signs, _dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    assert "WARNING: resolution mismatch between subtitle tracks" in capsys.readouterr().out
    assert signs == 2  # WARN ONLY -- both tracks' events still kept, no coordinate transform (V3)
    result = pysubs2.load(out_ass)
    assert {e.plaintext.strip() for e in result.events if e.style == "Sign"} == {"first", "second"}


def test_resolution_no_mismatch_no_warning(tmp_path, monkeypatch, capsys):
    track0 = _sign_track(text="first")
    track0.info["PlayResX"] = "1280"
    track0.info["PlayResY"] = "720"
    track1 = _sign_track(text="second")
    track1.info["PlayResX"] = "1280"
    track1.info["PlayResY"] = "720"

    status, *_ = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    assert "resolution mismatch" not in capsys.readouterr().out


def test_output_declares_a_coordinate_space_when_the_source_omits_one(tmp_path, monkeypatch):
    """A signs track with no PlayRes used to yield a script with none, leaving renderers on
    their 384x288 fallback while the dialogue had been sized for an invented 720 -- a 3.75x
    blow-up on 1080p. Measured on I Parry Everything S01E01, where a two-line card filled a
    third of the frame; One Pace, whose signs track declares 1440x1080, was fine throughout."""
    track0, track1 = _sign_track(text="first"), _sign_track(text="second")
    assert "PlayResY" not in track0.info, "fixture must reproduce the undeclared-canvas case"

    status, _signs, _dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)

    assert status == "ok"
    result = pysubs2.load(out_ass)
    assert result.info.get("PlayResY"), "the merged script must declare its own coordinate space"
    assert result.info.get("PlayResX"), "PlayResX too -- libass derives neither from the other"


def test_dubtitle_renders_the_same_size_whatever_canvas_is_declared(tmp_path, monkeypatch):
    """Sizes in an ass script are PlayRes units, so one fontsize is a DIFFERENT on-screen size
    per canvas. Pin the height the viewer actually sees, not the number in the file.

    This is what a floor in PlayRes units breaks: max(32, ...) forced fontsize 32 into a 288
    canvas, 120px on a 1080p screen against the 52px a declared 720 now produces."""

    def rendered_px(playres_y):
        t0, t1 = _sign_track(text="first"), _sign_track(text="second")
        if playres_y is not None:
            for t in (t0, t1):
                t.info["PlayResX"] = str(round(playres_y * 16 / 9))
                t.info["PlayResY"] = str(playres_y)
        _status, _s, _d, out = _two_track_build(tmp_path, monkeypatch, t0, t1)
        r = pysubs2.load(out)
        return r.styles["Dubtitles"].fontsize * 1080 / int(r.info["PlayResY"])

    undeclared, at720, at1080 = rendered_px(None), rendered_px(720), rendered_px(1080)

    assert abs(undeclared - at720) <= 2, f"undeclared {undeclared:.0f}px vs declared-720 {at720:.0f}px"
    assert abs(undeclared - at1080) <= 2, f"undeclared {undeclared:.0f}px vs declared-1080 {at1080:.0f}px"


@pytest.mark.parametrize("playres_y,fontsize,marginv", [(720, 35, 40), (1080, 52, 60)])
def test_dialogue_style_is_sized_for_a_42_character_line(tmp_path, monkeypatch, playres_y, fontsize, marginv):
    """52px at 1080p is the size at which a 42-character Arial line stays inside the 68%
    width budget; MarginV clears the player UI. Both scale with PlayRes, not pixels."""
    t0, t1 = _sign_track(text="first"), _sign_track(text="second")
    for t in (t0, t1):
        t.info["PlayResX"] = str(round(playres_y * 16 / 9))
        t.info["PlayResY"] = str(playres_y)
    status, _signs, _dub, out = _two_track_build(tmp_path, monkeypatch, t0, t1)
    assert status == "ok"
    st = pysubs2.load(out).styles["Dubtitles"]
    assert st.fontsize == fontsize
    assert st.marginv == marginv


# --- context isolation: the signs/songs source is never our own old dubtitle ---
#
# dub_signs_merge imports common.signs_sub_streams directly, so it inherits the TRACK_NAME
# exclusion with no code of its own. These two cases pin that inheritance end-to-end
# (real common.signs_sub_streams, ffprobe stubbed) rather than through a monkeypatched
# signs_sub_streams, which would only ever test the stub.


def _ffprobe_streams(monkeypatch, streams):
    import json as _json
    import types as _types

    def run(cmd, **kw):
        return _types.SimpleNamespace(stdout=_json.dumps({"streams": streams}), returncode=0)

    monkeypatch.setattr(common, "subprocess", _types.SimpleNamespace(run=run, DEVNULL=-3))


def _ass_stream(index, title=None, lang="eng"):
    tags = {"language": lang}
    if title is not None:
        tags["title"] = title
    return {"index": index, "codec_name": "ass", "tags": tags}


def test_build_reads_the_fansub_and_never_our_old_dubtitles_track(monkeypatch, tmp_path):
    extracted = []
    _ffprobe_streams(monkeypatch, [_ass_stream(2, title="English (Fansub)"), _ass_stream(3, title=common.TRACK_NAME)])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: extracted.append(idx) or False)
    dsm.build("fake-video.mkv", str(tmp_path / "dub.srt"), str(tmp_path / "out.ass"))
    assert extracted == [2]  # signs are lifted from the fansub only


def test_build_finds_no_signs_when_the_only_sub_is_our_dubtitle(monkeypatch, tmp_path):
    """No fallback: rather than re-lifting last version's signs out of our own output,
    the merge reports no-signs."""
    extracted = []
    _ffprobe_streams(monkeypatch, [_ass_stream(3, title=common.TRACK_NAME)])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: extracted.append(idx) or False)
    status, signs, added = dsm.build("fake-video.mkv", str(tmp_path / "dub.srt"), str(tmp_path / "out.ass"))
    assert status == "no-signs"
    assert extracted == []


# --- multi-layer typeset compositions must survive dedup ----------------------
#
# Fansub typesetters build a sign out of SEVERAL events stacked on the same
# \pos: a black backing copy on the low layer supplying the stroke/drop-shadow,
# and the visible copy on the layer above (often \bord0 plus a \t() that
# animates the fill to white). They share start, end, style and — because the
# colour lives entirely in override tags — identical PLAINTEXT.
#
# The dedup key used to be (start, end, style, plaintext), which collapsed such
# a pair to its FIRST member: the black backing layer. Every One Pace credit and
# caption rendered as solid black text instead of white-with-black-stroke, and
# the counts halved (Credits-207+ 32 source events -> 16 merged).


def _layered_track(style_name="Credits"):
    """One track holding a real two-layer composition (black backing + white top)."""
    t = pysubs2.SSAFile()
    t.styles[style_name] = pysubs2.SSAStyle()
    t.events = [
        pysubs2.SSAEvent(
            start=10, end=3490, style=style_name, layer=0, text=r"{\pos(100,922)\bord3\c&H000000&\1a&H00&}Video Editing"
        ),
        pysubs2.SSAEvent(
            start=10,
            end=3490,
            style=style_name,
            layer=1,
            text=r"{\pos(100,922)\bord0\c&H000000&\t(0,1001,1,\c&HFFFFFF&)}Video Editing",
        ),
    ]
    return t


def test_build_keeps_both_layers_of_a_stacked_sign(tmp_path, monkeypatch):
    """The white top layer must not be discarded as a duplicate of the black backing."""
    track = _layered_track()
    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track, pysubs2.SSAFile())
    assert status == "ok"
    result = pysubs2.load(out_ass)
    kept = [e for e in result.events if e.style == "Credits"]
    assert len(kept) == 2, "the stacked composition was collapsed to one layer"
    assert any(r"\c&HFFFFFF&" in e.text for e in kept), "the white top layer was dropped"


def test_build_still_dedups_the_same_sign_carried_by_two_tracks(tmp_path, monkeypatch):
    """Releases ship the same sign in both the full track and the signs/songs track.
    Byte-identical events must still collapse to one, or every sign renders twice."""
    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, _layered_track(), _layered_track())
    assert status == "ok"
    result = pysubs2.load(out_ass)
    assert len([e for e in result.events if e.style == "Credits"]) == 2


# --- song-span drop: whisper's OP/ED hallucinations dropped, fansub lyrics kept --------
#
# Measured on SAO S01E02: whisper mangles a Japanese-sung opening into pseudo-romaji and
# then invents English outright (avg_logprob -1.7 to -4.1 against -0.3/-0.7 for ordinary
# dialogue). The fansub's own Romaji/Kanji/English lyrics are kept (KEEP_STYLE/
# SONG_FAMILY_STYLE); the whisper cards timed inside that span are dropped instead.


def _song_track():
    """One signs track with an 'Opening' song block (0-5000ms) built from several
    syllable-timed events, the way a real karaoke track is -- not one event per song."""
    t = pysubs2.SSAFile()
    t.styles["Opening-Romaji-L1"] = pysubs2.SSAStyle()
    t.styles["Opening-English"] = pysubs2.SSAStyle()
    t.styles["Signs"] = pysubs2.SSAStyle()
    t.events = [
        pysubs2.SSAEvent(start=0, end=2000, style="Opening-Romaji-L1", text=r"{\k100}mi{\k100}so{\k100}ra"),
        pysubs2.SSAEvent(start=2000, end=5000, style="Opening-English", text="the translated lyric"),
        pysubs2.SSAEvent(start=20000, end=21000, style="Signs", text=r"{\pos(100,200)}a shop sign"),
    ]
    return t


def _dub_srt_with_cards(tmp_path):
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nWhisper hallucination during the OP\n\n"
        "2\n00:00:25,000 --> 00:00:27,000\nReal spoken dialogue after the OP\n\n",
        encoding="utf-8",
    )
    return str(dub_srt)


def test_dub_card_inside_a_song_span_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: _song_track().save(out) or True)
    out_ass = str(tmp_path / "out.ass")

    status, signs, dub = dsm.build("fake-video.mkv", _dub_srt_with_cards(tmp_path), out_ass)

    assert status == "ok"
    result = pysubs2.load(out_ass)
    dub_texts = {e.plaintext.strip() for e in result.events if e.style == "Dubtitles"}
    assert "Whisper hallucination during the OP" not in dub_texts
    assert "Real spoken dialogue after the OP" in dub_texts
    assert dub == 1  # only the surviving card counted


def test_fansub_song_lyrics_survive_alongside_the_drop(tmp_path, monkeypatch):
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: _song_track().save(out) or True)
    out_ass = str(tmp_path / "out.ass")

    dsm.build("fake-video.mkv", _dub_srt_with_cards(tmp_path), out_ass)

    result = pysubs2.load(out_ass)
    kept_texts = {e.plaintext.strip() for e in result.events if e.style != "Dubtitles"}
    assert "misora" in kept_texts  # Romaji sibling
    assert "the translated lyric" in kept_texts  # English sibling -- the reversed behaviour
    assert "a shop sign" in kept_texts  # ordinary sign, unaffected


def test_song_span_drop_logs_the_count(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: _song_track().save(out) or True)
    dsm.build("fake-video.mkv", _dub_srt_with_cards(tmp_path), str(tmp_path / "out.ass"))
    assert "song-span dropped 1 whisper dub card" in capsys.readouterr().out


def test_no_song_family_styles_means_no_drop(tmp_path, monkeypatch):
    """A signs track with ordinary sign events only must leave every dub card untouched.

    This test was originally named "..._one_pace_case" on the belief that One Pace had no
    OP/ED at all. Measured 2026-09-02: false. Most One Pace seasons do produce no spans,
    but S17 and S27 do, and S27 drops 25-26 cards an episode. The shape below is still
    worth pinning -- it is what makes the drop a no-op on a track with no song styles --
    but it is not "the One Pace case", and naming it that hid an unmeasured behaviour on
    the library's largest show."""
    track = pysubs2.SSAFile()
    track.styles["Signs"] = pysubs2.SSAStyle()
    track.events = [pysubs2.SSAEvent(start=0, end=1000, style="Signs", text=r"{\pos(1,1)}a sign")]
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: track.save(out) or True)

    status, signs, dub = dsm.build("fake-video.mkv", _dub_srt_with_cards(tmp_path), str(tmp_path / "out.ass"))

    assert status == "ok"
    assert dub == 2  # both dub cards survive -- nothing classified as a song span


# --- _song_spans boundaries: what the 2s merge gap includes and excludes ------
#
# R-2 (2026-09-02 beta review). The drop deletes dialogue over a blanket interval, and the
# only production evidence for it is a single read-only SAO S01E02 run this repository
# cannot reproduce. These pin the boundary behaviour of the pure functions so that a change
# to SONG_SPAN_MERGE_GAP_MS, or to the merge itself, is visible in the suite rather than in
# a shipped track. Two of them pin a KNOWN CEILING, not desirable behaviour; each says so.


def _spans(*pairs):
    """_song_spans over song-family-styled events with the given (start, end) ms."""
    evs = [pysubs2.SSAEvent(start=s, end=e, style="Opening-Romaji-L1") for s, e in pairs]
    return dsm._song_spans(evs)


def test_song_events_closer_than_the_gap_merge_into_one_span():
    """The case the gap exists for: SAO E02's opening is 2,142 syllable events, and each
    adjacent pair must collapse into the one span that matters."""
    assert _spans((0, 1000), (1500, 2500)) == [[0, 2500]]


def test_song_events_further_apart_than_the_gap_stay_separate_spans():
    """An OP and an ED are minutes apart. Ordinary dialogue between them must not sit
    inside a merged span."""
    assert _spans((0, 1000), (90000, 95000)) == [[0, 1000], [90000, 95000]]


def test_a_slow_ballad_leaves_its_own_gaps_uncovered_known_ceiling():
    """KNOWN CEILING, pinned deliberately. A ballad whose lyric events are more than 2s
    apart yields one span per line, not one span per song, so a whisper hallucination
    sitting in the instrumental gap is NOT dropped. That is under-drop -- the shipped track
    keeps a hallucinated card -- which is strictly safer than deleting real dialogue, and
    is why widening the gap is not the automatic answer. If a measured ballad shows this
    firing, the fix is per-event avg_logprob gating (see the debt: note in build()), not a
    larger blanket interval."""
    spans = _spans((0, 1000), (4000, 5000), (8000, 9000))
    assert spans == [[0, 1000], [4000, 5000], [8000, 9000]]
    assert not dsm._overlaps_any(2000, 3000, spans), "the gap is uncovered -- by design, for now"


def test_dialogue_inside_a_bridged_gap_is_dropped_known_ceiling():
    """KNOWN CEILING, pinned deliberately, and the sharpest edge of the whole feature: the
    merge extends a span ACROSS the gap between two song events, so a dub card that
    overlaps NEITHER event is still dropped. Two events 1.5s apart bridge into [0, 3500],
    and a card at [1800, 2200] -- entirely between the two lyrics -- is deleted.

    This is over-drop: it removes text, and the removal is silent apart from the count in
    the log line. It is bounded to the sub-2s window between two song-styled events, which
    no measured release has put dialogue into. Revisit with the same avg_logprob gate the
    build() debt: note names."""
    spans = _spans((0, 1000), (2500, 3500))
    assert spans == [[0, 3500]], "the 1.5s gap is under the 2s merge threshold"
    assert dsm._overlaps_any(1800, 2200, spans), "a card in the bridged gap is dropped"


def test_narration_over_an_opening_is_dropped_known_ceiling(tmp_path, monkeypatch):
    """KNOWN CEILING, pinned deliberately, end to end. A show that narrates over its OP
    loses that narration from the dub track along with the lyrics -- the build() debt: note
    is the record of that trade. This test is what fires when someone gates the drop on
    confidence instead of on the span."""
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: _song_track().save(out) or True)
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text(
        "1\n00:00:02,500 --> 00:00:04,500\nMy name is Kirito, and this is how it started.\n\n"
        "2\n00:00:25,000 --> 00:00:27,000\nReal spoken dialogue after the OP\n\n",
        encoding="utf-8",
    )

    status, _signs, dub = dsm.build("fake-video.mkv", str(dub_srt), str(tmp_path / "out.ass"))

    assert status == "ok"
    assert dub == 1, "the narration is dropped with the song span -- documented, not desired"


# --- Item 1: cross-track de-duplication --------------------------------------


def test_cross_track_dedup_two_groups_same_sign(tmp_path, monkeypatch, capsys):
    track0 = _sign_track(style_name="Sign1", fontname="Verdana", fontsize=35.0, text="Tokyo Tower")
    track0.events[0].text = r"{\pos(100,200)\fs35}Tokyo Tower"
    track0.events[0].start = 1000
    track0.events[0].end = 3000

    track1 = _sign_track(style_name="Sign2", fontname="Tahoma", fontsize=45.0, text="Tokyo Tower")
    track1.events[0].text = r"{\pos(120,210)\fs45\c&H00FFFF&}Tokyo Tower"
    track1.events[0].start = 1100
    track1.events[0].end = 2900

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 1
    res = pysubs2.load(out_ass)
    sign_events = [e for e in res.events if e.style != "Dubtitles"]
    assert len(sign_events) == 1
    assert sign_events[0].text == r"{\pos(100,200)\fs35}Tokyo Tower"
    assert "cross-track dedup: dropped 1 duplicate event(s) from stream 1" in capsys.readouterr().out
    assert "Sign2" not in res.styles


def test_cross_track_dedup_same_song_karaoke(tmp_path, monkeypatch):
    track0 = pysubs2.SSAFile()
    track0.styles["Opening-Romaji"] = pysubs2.SSAStyle()
    track0.events = [
        pysubs2.SSAEvent(start=1000, end=4000, style="Opening-Romaji", text=r"{\k50}la{\k50}la"),
    ]

    track1 = pysubs2.SSAFile()
    track1.styles["OP"] = pysubs2.SSAStyle()
    track1.events = [
        pysubs2.SSAEvent(start=1200, end=3800, style="OP", text=r"{\k40}la{\k60}la"),
    ]

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 1
    res = pysubs2.load(out_ass)
    sign_events = [e for e in res.events if e.style != "Dubtitles"]
    assert len(sign_events) == 1
    assert sign_events[0].text == r"{\k50}la{\k50}la"


def test_cross_track_dedup_sign_only_in_second_track_kept(tmp_path, monkeypatch):
    track0 = _sign_track(style_name="Sign0", text="Common Sign")
    track0.events[0].start = 1000
    track0.events[0].end = 3000
    ev_extra0 = pysubs2.SSAEvent(start=8000, end=9000, style="Sign0", text=r"{\pos(10,10)}Track 0 Extra")
    track0.events.append(ev_extra0)

    track1 = _sign_track(style_name="Sign1", text="Common Sign")
    track1.events[0].start = 1000
    track1.events[0].end = 3000
    ev_unique = pysubs2.SSAEvent(start=5000, end=7000, style="UniqueSign", text=r"{\pos(50,50)}Unique Second Track Sign")
    track1.styles["UniqueSign"] = pysubs2.SSAStyle(fontname="Georgia")
    track1.events.append(ev_unique)

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 3
    res = pysubs2.load(out_ass)
    texts = [e.plaintext.strip() for e in res.events if e.style != "Dubtitles"]
    assert "Unique Second Track Sign" in texts
    assert "Common Sign" in texts
    assert "Track 0 Extra" in texts
    assert "UniqueSign" in res.styles


def test_cross_track_dedup_two_stacked_events_inside_one_track_both_kept(tmp_path, monkeypatch):
    track0 = _layered_track()
    track1 = pysubs2.SSAFile()

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 2
    res = pysubs2.load(out_ass)
    sign_events = [e for e in res.events if e.style != "Dubtitles"]
    assert len(sign_events) == 2


def test_cross_track_dedup_non_overlapping_repeats_both_kept(tmp_path, monkeypatch):
    track0 = _sign_track(style_name="Sign0", text="Repeated Sign")
    track0.events[0].start = 1000
    track0.events[0].end = 2000

    track1 = _sign_track(style_name="Sign1", text="Repeated Sign")
    track1.events[0].start = 5000
    track1.events[0].end = 6000

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 2
    res = pysubs2.load(out_ass)
    sign_events = [e for e in res.events if e.style != "Dubtitles"]
    assert len(sign_events) == 2


# --- Item 2: dialogue font matching ------------------------------------------


def _track_with_dialogue(fontname="Arial", style_name="Default"):
    t = pysubs2.SSAFile()
    t.styles[style_name] = pysubs2.SSAStyle(fontname=fontname)
    t.styles["Sign"] = pysubs2.SSAStyle(fontname="Georgia")
    t.events = [
        pysubs2.SSAEvent(start=1000, end=3000, style=style_name, text="Spoken dialogue line 1"),
        pysubs2.SSAEvent(start=3500, end=5500, style=style_name, text="Spoken dialogue line 2"),
        pysubs2.SSAEvent(start=6000, end=7000, style="Sign", text=r"{\pos(10,20)}A sign"),
    ]
    return t


def test_fansub_font_attachment_present(tmp_path, monkeypatch):
    track = _track_with_dialogue(fontname="WildWords", style_name="Default")
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: track.save(out) or True)
    monkeypatch.setattr(dsm, "list_attachment_filenames", lambda video: ["wildwords-regular.ttf"])

    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub line\n\n", encoding="utf-8")
    out_ass = str(tmp_path / "out.ass")

    status, signs, dub = dsm.build("fake.mkv", str(dub_srt), out_ass)
    assert status == "ok"
    res = pysubs2.load(out_ass)
    assert res.styles["Dubtitles"].fontname == "WildWords"


def test_fansub_font_no_attachment_exotic_font_falls_back_to_arial(tmp_path, monkeypatch, capsys):
    track = _track_with_dialogue(fontname="WildWords", style_name="Default")
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: track.save(out) or True)
    monkeypatch.setattr(dsm, "list_attachment_filenames", lambda video: [])

    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub line\n\n", encoding="utf-8")
    out_ass = str(tmp_path / "out.ass")

    status, signs, dub = dsm.build("fake.mkv", str(dub_srt), out_ass)
    assert status == "ok"
    res = pysubs2.load(out_ass)
    assert res.styles["Dubtitles"].fontname == "Arial"
    out = capsys.readouterr().out
    assert "falling back to Arial" in out


def test_fansub_font_safe_set_without_attachment_used(tmp_path, monkeypatch):
    track = _track_with_dialogue(fontname="Verdana", style_name="Default")
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: track.save(out) or True)
    monkeypatch.setattr(dsm, "list_attachment_filenames", lambda video: [])

    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub line\n\n", encoding="utf-8")
    out_ass = str(tmp_path / "out.ass")

    status, signs, dub = dsm.build("fake.mkv", str(dub_srt), out_ass)
    assert status == "ok"
    res = pysubs2.load(out_ass)
    assert res.styles["Dubtitles"].fontname == "Verdana"


def test_fansub_font_leading_at_symbol_stripped(tmp_path, monkeypatch):
    track = _track_with_dialogue(fontname="@Verdana", style_name="Main")
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: track.save(out) or True)
    monkeypatch.setattr(dsm, "list_attachment_filenames", lambda video: [])

    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub line\n\n", encoding="utf-8")
    out_ass = str(tmp_path / "out.ass")

    status, signs, dub = dsm.build("fake.mkv", str(dub_srt), out_ass)
    assert status == "ok"
    res = pysubs2.load(out_ass)
    assert res.styles["Dubtitles"].fontname == "Verdana"


def test_fansub_font_no_dialogue_style_falls_back_to_arial(tmp_path, monkeypatch):
    track = pysubs2.SSAFile()
    track.styles["Sign"] = pysubs2.SSAStyle(fontname="Arial")
    track.events = [pysubs2.SSAEvent(start=1000, end=2000, style="Sign", text=r"{\pos(10,10)}Sign only")]

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: track.save(out) or True)
    monkeypatch.setattr(dsm, "list_attachment_filenames", lambda video: ["somefont.ttf"])

    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub line\n\n", encoding="utf-8")
    out_ass = str(tmp_path / "out.ass")

    status, signs, dub = dsm.build("fake.mkv", str(dub_srt), out_ass)
    assert status == "ok"
    res = pysubs2.load(out_ass)
    assert res.styles["Dubtitles"].fontname == "Arial"


# --- Item 1 fix: drawing vs clipped text & drawing proximity ------------------


def test_events_match_clipped_text_different_content_kept():
    p = pysubs2.SSAEvent(start=0, end=2000, style="Sign", text=r"{\pos(5,5)\clip(0,0,300,80)}LIBRARY")
    s = pysubs2.SSAEvent(start=0, end=2000, style="Signs", text=r"{\pos(800,400)\clip(600,300,900,500)}CAFE")
    assert not dsm._events_match(p, s)


def test_events_match_drawing_vs_clipped_text_kept():
    p = pysubs2.SSAEvent(start=0, end=5000, style="Sign", text=r"{\p1}m 0 0 l 100 0 100 100")
    s = pysubs2.SSAEvent(start=1000, end=3000, style="Signs", text=r"{\pos(800,400)\clip(600,300,900,500)}EXIT")
    assert not dsm._events_match(p, s)


def test_events_match_drawings_distant_positions_kept():
    p = pysubs2.SSAEvent(start=0, end=2000, style="Sign", text=r"{\p1\pos(10,10)}m 0 0 l 9 0 9 9")
    s = pysubs2.SSAEvent(start=0, end=2000, style="Signs", text=r"{\p1\pos(900,600)}m 0 0 l 5 0 2 7")
    assert not dsm._events_match(p, s)


def test_events_match_drawings_near_positions_deduped():
    p = pysubs2.SSAEvent(start=0, end=2000, style="Sign", text=r"{\p1\pos(100,100)}m 0 0 l 9 0 9 9")
    s = pysubs2.SSAEvent(start=0, end=2000, style="Signs", text=r"{\p1\pos(110,110)}m 0 0 l 9 0 9 9")
    assert dsm._events_match(p, s)


# --- Item 2 fix: song events matching, scripts & language hints ---------------


def test_song_events_secondary_english_translation_kept_when_primary_is_romaji():
    p = pysubs2.SSAEvent(start=0, end=3000, style="OP Romaji", text=r"{\k20}kimi{\k20}no")
    s = pysubs2.SSAEvent(start=0, end=3000, style="OP English", text=r"{\an8}Your name")
    assert not dsm._events_match(p, s)


def test_song_events_different_lyrics_same_time_kept():
    p = pysubs2.SSAEvent(start=0, end=3000, style="OP Romaji", text=r"{\k20}kimi")
    s = pysubs2.SSAEvent(start=0, end=3000, style="OP-Romaji", text=r"{\k20}sora")
    assert not dsm._events_match(p, s)


def test_song_events_kanji_vs_latin_kept():
    p = pysubs2.SSAEvent(start=0, end=3000, style="OP", text=r"{\k20}君の")
    s = pysubs2.SSAEvent(start=0, end=3000, style="OP", text=r"{\k20}kimino")
    assert not dsm._events_match(p, s)


def test_song_events_same_romaji_different_syllable_splits_deduped():
    p = pysubs2.SSAEvent(start=0, end=3000, style="OP Romaji", text=r"{\k20}ki{\k20}mi")
    s = pysubs2.SSAEvent(start=200, end=3200, style="OP-Romaji", text=r"{\k40}kimi")
    assert dsm._events_match(p, s)


# --- Item 3 fix: bisect window performance bound ------------------------------


def test_cross_track_dedup_perf_bounded(tmp_path, monkeypatch):
    import time

    def tr(off):
        return [
            pysubs2.SSAEvent(
                start=i * 600 + off,
                end=i * 600 + off + 1500,
                style="Signs",
                text=f"{{\\pos(100,100)}}SIGN {i}",
            )
            for i in range(2000)
        ]

    t0 = pysubs2.SSAFile()
    t0.styles["Signs"] = pysubs2.SSAStyle()
    t0.events = tr(0)
    t1 = pysubs2.SSAFile()
    t1.styles["Signs"] = pysubs2.SSAStyle()
    t1.events = tr(100)

    calls = 0
    orig_match = dsm._events_match

    def counting_match(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_match(*args, **kwargs)

    monkeypatch.setattr(dsm, "_events_match", counting_match)
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0, 1])

    def extract_fake(video, idx, out_path):
        (t0 if idx == 0 else t1).save(out_path)
        return True

    monkeypatch.setattr(dsm, "extract", extract_fake)
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub\n\n", encoding="utf-8")
    out_ass = str(tmp_path / "out.ass")

    t_start = time.perf_counter()
    status, signs, dub = dsm.build("fake.mkv", str(dub_srt), out_ass)
    elapsed = time.perf_counter() - t_start

    assert status == "ok"
    assert calls < 50_000, f"too many checks: {calls} (quadratic scan not using bisect window)"
    assert elapsed < 3.0, f"took too long: {elapsed:.2f}s"


# --- Item 4: mutation coverage (primary selection & overlap thresholds) -------


def test_primary_track_selection_more_events_wins(tmp_path, monkeypatch, capsys):
    track0 = _sign_track(style_name="SignA", text="Tokyo Tower")
    track0.events[0].text = r"{\pos(100,200)\fs35}Tokyo Tower"
    track0.events[0].start = 1000
    track0.events[0].end = 3000

    track1 = _sign_track(style_name="SignB", text="Tokyo Tower")
    track1.events[0].text = r"{\pos(120,210)\fs40}Tokyo Tower"
    track1.events[0].start = 1000
    track1.events[0].end = 3000
    track1.events.append(pysubs2.SSAEvent(start=5000, end=7000, style="SignB", text=r"{\pos(200,300)}Shinjuku"))

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 2
    res = pysubs2.load(out_ass)
    sign_texts = [e.text for e in res.events if e.style != "Dubtitles"]
    assert r"{\pos(120,210)\fs40}Tokyo Tower" in sign_texts
    assert r"{\pos(100,200)\fs35}Tokyo Tower" not in sign_texts
    assert "cross-track dedup: dropped 1 duplicate event(s) from stream 0" in capsys.readouterr().out


def test_overlap_threshold_40_percent_kept(tmp_path, monkeypatch):
    track0 = _sign_track(style_name="Sign0", text="Same Sign")
    track0.events[0].start = 1000
    track0.events[0].end = 3000

    track1 = _sign_track(style_name="Sign1", text="Same Sign")
    track1.events[0].start = 2200
    track1.events[0].end = 4200

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 2


def test_overlap_threshold_60_percent_deduped(tmp_path, monkeypatch):
    track0 = _sign_track(style_name="Sign0", text="Same Sign")
    track0.events[0].start = 1000
    track0.events[0].end = 3000

    track1 = _sign_track(style_name="Sign1", text="Same Sign")
    track1.events[0].start = 1800
    track1.events[0].end = 3800

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 1


# --- Item 5: font attachment matching ----------------------------------------


def test_font_attachment_matching_unidirectional_and_unicode(tmp_path, monkeypatch):
    def resolve_font(candidate_font, attachments):
        track = _track_with_dialogue(fontname=candidate_font, style_name="Default")
        loaded_tracks = [{"subs": track, "src_events": track.events, "kept_events": []}]
        monkeypatch.setattr(dsm, "list_attachment_filenames", lambda v: attachments)
        return dsm.resolve_dialogue_font("fake.mkv", loaded_tracks, loaded_tracks[0])

    # False positives from reverse matching (norm_att in norm_font) must NOT match:
    # "Gill Sans" vs "Sans.ttf", "Arial Rounded MT Bold" vs "Arial.ttf", "Fontin Sans" vs "Font.ttf"
    assert resolve_font("Gill Sans", ["Sans.ttf"]) == "Arial"
    assert resolve_font("Arial Rounded MT Bold", ["Arial.ttf"]) == "Arial"
    assert resolve_font("Fontin Sans", ["Font.ttf"]) == "Arial"

    # Forward matching (norm_font in norm_att) matches
    assert resolve_font("CC Wild Words", ["CCWildWords-Regular.ttf"]) == "CC Wild Words"
    assert resolve_font("Fontin Sans", ["FontinSans-Regular.otf"]) == "Fontin Sans"

    # Unicode / non-ASCII font matching
    assert resolve_font("ＭＳ ゴシック", ["ＭＳ ゴシック.ttf"]) == "ＭＳ ゴシック"


# --- Item 6: Z-order & style collisions ---------------------------------------


def test_secondary_sign_layer_preserved_and_style_conflict_logged(tmp_path, monkeypatch, capsys):
    track0 = pysubs2.SSAFile()
    track0.styles["Sign"] = pysubs2.SSAStyle(fontname="Arial", fontsize=40.0)
    track0.styles["OtherSign"] = pysubs2.SSAStyle(fontname="Arial", fontsize=30.0)
    track0.events = [
        pysubs2.SSAEvent(start=1000, end=3000, style="Sign", layer=1, text=r"{\pos(100,200)}Primary Banner"),
        pysubs2.SSAEvent(start=5000, end=7000, style="OtherSign", layer=1, text=r"{\pos(100,400)}Primary Sign 2"),
    ]

    track1 = pysubs2.SSAFile()
    track1.styles["Sign"] = pysubs2.SSAStyle(fontname="Verdana", fontsize=50.0)
    track1.styles["OtherSign"] = pysubs2.SSAStyle(fontname="Tahoma", fontsize=60.0)
    track1.events = [
        # Surviving secondary sign at the SAME time interval (1000-3000), higher layer (layer 2)
        pysubs2.SSAEvent(start=1000, end=3000, style="Sign", layer=2, text=r"{\pos(400,200)}Secondary Text"),
        # Duplicate secondary sign at 5000-7000 that gets dropped by dedup
        pysubs2.SSAEvent(start=5000, end=7000, style="OtherSign", layer=1, text=r"{\pos(100,400)}Primary Sign 2"),
    ]

    status, signs, dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    assert signs == 3  # 2 primary + 1 surviving secondary
    res = pysubs2.load(out_ass)

    sec_ev = [e for e in res.events if "Secondary Text" in e.text][0]
    pri_ev = [e for e in res.events if "Primary Banner" in e.text][0]
    dub_ev = [e for e in res.events if e.style == "Dubtitles"][0]

    # Dubtitles is on layer 0; signs are shifted up by 1 layer
    assert dub_ev.layer == 0
    assert pri_ev.layer == 2
    assert sec_ev.layer == 3
    assert sec_ev.layer > pri_ev.layer > dub_ev.layer

    out = capsys.readouterr().out
    # Style collision logged for surviving secondary event's colliding style 'Sign'
    assert out.count("style conflict: 'Sign' — font/size differ, using first definition") == 1
    # Dropped secondary event's style 'OtherSign' should NOT trigger a style conflict log
    assert "style conflict: 'OtherSign'" not in out


# --- Follow-up 1: PlayRes declared as a float / padded / garbage -------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1920", 1920),
        ("1920.0", 1920),
        ("1920.5", 1920),
        (" 1080 ", 1080),
        ("", 7),
        (None, 7),
        ("abc", 7),
        ("nan", 7),
        ("inf", 7),
        ("-5", 7),
    ],
)
def test_parse_playres_tolerates_floats_whitespace_and_garbage(raw, expected):
    assert dsm._parse_playres(raw, 7) == expected


def test_build_with_float_playres_merges_and_keeps_the_declared_canvas(tmp_path, monkeypatch):
    track0, track1 = _sign_track(text="first"), _sign_track(text="second")
    for t in (track0, track1):
        t.info["PlayResX"], t.info["PlayResY"] = "1920.0", "1080.5"
    status, _signs, _dub, out_ass = _two_track_build(tmp_path, monkeypatch, track0, track1)
    assert status == "ok"
    out = pysubs2.load(out_ass)
    assert (int(float(out.info["PlayResX"])), int(float(out.info["PlayResY"]))) == (1920, 1080)


# --- Follow-up 2: a chorus line differing by one word is not a duplicate -----


def test_song_chorus_lines_differing_by_one_word_are_kept():
    p = pysubs2.SSAEvent(start=0, end=3000, style="OP Romaji", text=r"{\k20}we will never give up on this dream")
    s = pysubs2.SSAEvent(start=0, end=3000, style="OP-Romaji", text=r"{\k20}we will never give in on this dream")
    assert not dsm._events_match(p, s)


def test_song_line_with_a_trailing_particle_is_still_collapsed():
    p = pysubs2.SSAEvent(start=0, end=3000, style="OP Romaji", text=r"{\k20}Shinjitsu")
    s = pysubs2.SSAEvent(start=0, end=3000, style="OP-Romaji", text=r"{\k20}Shinjitsu no")
    assert dsm._events_match(p, s)


def test_song_line_with_a_typo_in_one_word_is_still_collapsed():
    p = pysubs2.SSAEvent(start=0, end=3000, style="OP Romaji", text=r"{\k20}we will never give up on this dream")
    s = pysubs2.SSAEvent(start=0, end=3000, style="OP-Romaji", text=r"{\k20}we wil never give up on this dream")
    assert dsm._events_match(p, s)


# --- Follow-up 3: drawing proximity is 10% of PlayRes; unpositioned drawings compare paths ---


def _drawing(text, start=0, end=2000, style="Sign"):
    return pysubs2.SSAEvent(start=start, end=end, style=style, text=text)


def test_drawings_150px_apart_on_a_1280_canvas_are_kept():
    p = _drawing(r"{\p1\pos(100,100)}m 0 0 l 9 0 9 9")
    s = _drawing(r"{\p1\pos(250,100)}m 0 0 l 9 0 9 9", style="Signs")
    assert not dsm._events_match(p, s)


def test_drawings_within_10_percent_are_still_collapsed():
    p = _drawing(r"{\p1\pos(100,100)}m 0 0 l 9 0 9 9")
    s = _drawing(r"{\p1\pos(220,160)}m 0 0 l 9 0 9 9", style="Signs")
    assert dsm._events_match(p, s)


def test_the_window_follows_the_declared_play_res():
    p = _drawing(r"{\p1\pos(100,100)}m 0 0 l 9 0 9 9")
    s = _drawing(r"{\p1\pos(250,100)}m 0 0 l 9 0 9 9", style="Signs")
    assert dsm._events_match(p, s, (1920, 1080))


def test_unpositioned_drawings_with_different_paths_are_kept():
    p = _drawing(r"{\p1}m 0 0 l 100 0 100 100")
    s = _drawing(r"{\p1}m 0 0 b 5 5 9 9 3 3", style="Signs")
    assert not dsm._events_match(p, s)


def test_unpositioned_drawings_with_the_same_path_are_collapsed_whatever_the_spacing():
    p = _drawing(r"{\p1}m 0 0 l 100 0 100 100")
    s = _drawing("{\\p1}m  0 0\tl 100 0   100 100 ", style="Signs")
    assert dsm._events_match(p, s)


# --- Follow-up 4: a few very long primary events must not widen every other event's window ---


def _count_match_calls(tmp_path, monkeypatch, primary_extra):
    def tr(off):
        return [
            pysubs2.SSAEvent(start=i * 600 + off, end=i * 600 + off + 1500, style="Signs", text=f"{{\\pos(100,100)}}SIGN {i}")
            for i in range(2000)
        ]

    t0 = pysubs2.SSAFile()
    t0.styles["Signs"] = pysubs2.SSAStyle()
    t0.events = tr(0) + primary_extra
    t1 = pysubs2.SSAFile()
    t1.styles["Signs"] = pysubs2.SSAStyle()
    t1.events = tr(100)
    calls = 0
    orig_match = dsm._events_match

    def counting_match(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_match(*args, **kwargs)

    monkeypatch.setattr(dsm, "_events_match", counting_match)
    status, signs, _dub, _out = _two_track_build(tmp_path, monkeypatch, t0, t1)
    assert status == "ok"
    return calls, signs


def test_long_primary_events_do_not_blow_up_the_number_of_comparisons(tmp_path, monkeypatch):
    base_calls, _ = _count_match_calls(tmp_path, monkeypatch, [])
    long_karaoke = [
        pysubs2.SSAEvent(start=i * 300_000, end=i * 300_000 + 120_000, style="OP", text=r"{\k20}la{\k20}la") for i in range(3)
    ]
    calls, _ = _count_match_calls(tmp_path, monkeypatch, long_karaoke)
    assert calls <= 3 * base_calls, f"{calls} comparisons vs {base_calls} without the long events"


def test_bisect_window_gives_the_same_survivors_as_a_full_scan(tmp_path, monkeypatch):
    import random

    texts = ["EXIT", "CAFE", "GATE", "OPEN"]

    def rand_track(rng, n, long_ones):
        t = pysubs2.SSAFile()
        t.styles["Signs"] = pysubs2.SSAStyle()
        for _ in range(n):
            start = rng.randrange(0, 600_000, 10)
            dur = rng.choice([0, 500, 2000, 8000])
            t.events.append(
                pysubs2.SSAEvent(start=start, end=start + dur, style="Signs", text=f"{{\\pos(10,10)}}{rng.choice(texts)}")
            )
        for _ in range(long_ones):
            start = rng.randrange(0, 400_000, 10)
            t.events.append(pysubs2.SSAEvent(start=start, end=start + 120_000, style="Signs", text=r"{\pos(10,10)}EXIT"))
        return t

    def kept(track):
        seen, out = set(), []
        for e in track.events:
            k = (int(e.start), int(e.end), e.style, e.layer, e.text)
            if dsm.keep_event(e) and k not in seen:
                seen.add(k)
                out.append(e)
        return out

    for seed in range(8):
        rng = random.Random(seed)
        t0, t1 = rand_track(rng, 120, seed % 3), rand_track(rng, 100, 0)
        primary, secondary = kept(t0), kept(t1)
        if len(secondary) > len(primary):  # build() takes the track with more kept events as the primary
            primary, secondary = secondary, primary
        expected = sorted(
            [(e.start, e.end, e.text) for e in primary]
            + [(e.start, e.end, e.text) for e in secondary if not any(dsm._events_match(p, e, (1280, 720)) for p in primary)]
        )
        sub = tmp_path / str(seed)
        sub.mkdir()
        _status, _signs, _dub, out_ass = _two_track_build(sub, monkeypatch, t0, t1)
        got = sorted((e.start, e.end, e.text) for e in pysubs2.load(out_ass).events if e.style != "Dubtitles")
        assert got == expected, f"seed {seed}"


# --- mixed dialogue+signs track: a bare \an / \fad is not sign evidence on a dialogue style ---
#
# Measured 2026-11-16 over the first episode of 27 shows. Fansub DIALOGUE carries a bare {\an8} (moved up, clear of a sign)
# or a bare {\fad}: Berserk (1997) and JUJUTSU KAISEN, both read as ONE mixed track, leaked
# ten such lines into the output as "signs" -- the fansub's translation of the Japanese script
# at the top of the screen, over the dub. The very same bare \fad is the ONLY thing that keeps
# 239 English song-translation lines on styles like "OP English" / "ED_Eng", so the rule is
# scoped to dialogue-named styles in a mixed track and nothing else.


@pytest.mark.parametrize(
    "style,text",
    [
        ("Default", r"{\an8}Check this out!"),  # JUJUTSU KAISEN S01E01
        ("Default", r"{\i1\an8}Hello, Sugisawa Hospital."),  # JUJUTSU KAISEN S01E01
        ("Default", r"{\fade(0,300)}It didn't feel like I was, though."),  # JUJUTSU KAISEN S01E01
        ("main", r"{\an8}They're back again..."),  # Berserk (1997) S01E01
        ("Default", r"{\an8\fad(150,150)}Long time no see."),
    ],
)
def test_mixed_track_drops_dialogue_carrying_only_a_bare_alignment_or_fade(style, text):
    assert not dsm.keep_event(ev(text=text, style=style), mixed_track=True)


@pytest.mark.parametrize(
    "style,text",
    [
        ("Default", r"{\pos(100,200)}a sign on the dialogue style"),
        ("Default", r"{\an8\move(0,0,10,10)}a moving sign"),
        ("Default", r"{\an8\k30}ka{\k30}ra"),
        ("Default", r"{\an7\p1}m 0 0 l 10 0 10 10{\p0}"),
        ("Default", r"{\an8\clip(0,0,10,10)}clipped"),
        ("Default", r"{\an8\t(0,500,\fscx120)}growing"),
    ],
)
def test_mixed_track_keeps_a_dialogue_styled_event_with_hard_sign_evidence(style, text):
    assert dsm.keep_event(ev(text=text, style=style), mixed_track=True)


@pytest.mark.parametrize(
    "style,text",
    [
        ("OP English", r"{\be1\fad(250,0)}Day after day, I awake in a daze,"),  # Angel Beats!
        ("ED_Eng", r"{\bord0\blur0.6\fad(250,250)}Your dreams are where your heart is"),  # Attack on Titan
        ("op", r"{\fad(100,100)\fax-0.21}Feel no shame about shape."),  # Berserk (1997), a MIXED track
        ("OP1", r"{\fade(220,250)\be2}Without a personality, my memories are all I have"),  # JJK, MIXED
        ("Crybaby - TS", r"{\an7}KODA MOYURU"),  # Devilman Crybaby typeset
        ("Sign", r"{\an8}SHOP"),
    ],
)
def test_mixed_track_still_keeps_bare_tagged_events_on_non_dialogue_styles(style, text):
    assert dsm.keep_event(ev(text=text, style=style), mixed_track=True)


def test_outside_a_mixed_track_a_bare_alignment_on_a_dialogue_style_is_still_kept():
    # A title-identified signs track is the release's own curated list, and groups reuse
    # "Default" for it (MARRIAGETOXIN S01E01). Nothing measured says a bare \an8 there is
    # dialogue, so that behaviour is deliberately unchanged.
    assert dsm.keep_event(ev(text=r"{\an8}Top sign", style="Default"))
    assert dsm.keep_event(ev(text=r"{\an8}Top sign", style="Default"), mixed_track=False)


def _mixed_build(tmp_path, monkeypatch, dedicated):
    srt = tmp_path / "ep.eng.dubtitles.srt.work"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nDub one\n\n", encoding="utf-8")
    track = pysubs2.SSAFile()
    track.styles["Default"] = pysubs2.SSAStyle()
    track.append(pysubs2.SSAEvent(start=1000, end=2000, text="Plain fansub dialogue.", style="Default"))
    track.append(pysubs2.SSAEvent(start=2000, end=3000, text=r"{\an8}Top fansub dialogue.", style="Default"))
    track.append(pysubs2.SSAEvent(start=5000, end=6000, text=r"{\pos(100,100)}a sign", style="Default"))

    def fake_extract(video, idx, out_path):
        track.save(out_path)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "signs_track_dedicated", lambda video, langs: dedicated)
    monkeypatch.setattr(dsm, "extract", fake_extract)
    out = str(tmp_path / "out.ass")
    status, signs, dub = dsm.build("fake.mkv", str(srt), out)
    assert status == "ok"
    return signs, [e.plaintext.strip() for e in pysubs2.load(out, format_="ass").events if e.style != "Dubtitles"]


def test_build_lifts_unplaced_lines_of_a_text_forced_track_to_the_top(tmp_path, monkeypatch):
    """#414: a SubRip forced track converts to ASS with every line at the bottom, under the dub
    dialogue. Lines with no placement go to the top; an explicit placement is kept."""
    srt = tmp_path / "ep.eng.dubtitles.srt.work"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub line.\n\n", encoding="utf-8")
    track = pysubs2.SSAFile()
    track.append(pysubs2.SSAEvent(start=2000, end=3000, text="NIGHT CITY POLICE", style="Default"))
    track.append(pysubs2.SSAEvent(start=5000, end=6000, text=r"{\an8}EXIT", style="Default"))
    track.append(pysubs2.SSAEvent(start=7000, end=8000, text=r"{\an2}a bottom line", style="Default"))

    def fake_extract(video, idx, out_path):
        track.save(out_path)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "signs_track_dedicated", lambda video, langs: True)
    monkeypatch.setattr(dsm, "signs_track_is_text", lambda video, langs: True)
    monkeypatch.setattr(dsm, "extract", fake_extract)
    out = str(tmp_path / "out.ass")
    status, signs, _dub = dsm.build("fake.mkv", str(srt), out)
    assert status == "ok" and signs == 3
    got = {e.plaintext.strip(): e.text for e in pysubs2.load(out, format_="ass").events if e.style != "Dubtitles"}
    assert got["NIGHT CITY POLICE"].startswith(r"{\an8}")
    assert got["EXIT"].count(r"\an8") == 1
    assert r"\an8" not in got["a bottom line"]


def test_build_on_a_mixed_track_does_not_ship_top_aligned_fansub_dialogue(tmp_path, monkeypatch):
    signs, texts = _mixed_build(tmp_path, monkeypatch, dedicated=False)
    assert (signs, texts) == (1, ["a sign"])


def test_build_on_a_named_signs_track_keeps_every_event(tmp_path, monkeypatch):
    # Was "is_unchanged" (2 of 3 kept) until the named-track rule below: the release put all
    # three in its signs track, so all three are signs.
    signs, texts = _mixed_build(tmp_path, monkeypatch, dedicated=True)
    assert signs == 3 and sorted(texts) == ["Plain fansub dialogue.", "Top fansub dialogue.", "a sign"]


# --- a track that names itself as the signs track is kept whole ---------------------------
#
# Measured 2026-11-16 on the first episode of 27 shows, 19 of which have a title-identified
# signs/songs track. The per-event classifier dropped 57 live events from three of them, and
# every one was a real sign or song line that the dub does not cover:
#   Chainsaw Man      35  opening translation on style "OP", untagged or only \alpha/\blur
#   Steins;Gate       13  opening translation on "op trans"; 5 phone-screen signs on "CellphoneL"
#   Devilman Crybaby   4  typeset name cards on "Crybaby - TS"
# The classifier exists to pick signs OUT of a dialogue track. A track the release itself
# curated as signs/songs has no dialogue to pick around, so nothing is guessed there.


@pytest.mark.parametrize(
    "style,text",
    [
        ("CellphoneL", r"{\blur3}Mayuri \NRe: Upa..."),  # Steins;Gate S01E01
        ("Crybaby - TS", "KODA MOYURU TEAMMATE MURDERED"),  # Devilman Crybaby S01E01
        ("Default", "an untagged line on the style a group reused for signs"),
    ],
)
def test_named_signs_track_keeps_events_the_classifier_would_drop(style, text):
    e = ev(text=text, style=style)
    assert not dsm.keep_event(e), "precondition: the per-event classifier drops this"
    assert dsm.keep_event(e, named_signs_track=True)


def test_named_signs_track_still_drops_comments_empties_and_player_warnings():
    assert not dsm.keep_event(pysubs2.SSAEvent(text="template line", style="OP", type="Comment"), named_signs_track=True)
    assert not dsm.keep_event(ev(text=r"{\i1}{\i0}", style="OP"), named_signs_track=True)
    assert not dsm.keep_event(ev(text="Your player does not support ASS.", style="Warning"), named_signs_track=True)


# --- 2.2 an episode with no kept signs must stay an .srt, not become an .ass --------------
#
# A track that LOADS but keeps nothing is the ordinary no-signs episode: a mixed JA+EN
# dialogue track carries the spoken lines, keep_event() rejects every one of them, and only
# the dub dialogue is left. build() returned "no-signs" only when no stream loaded at all, so
# this case ran on and wrote an .ass holding nothing but the Dubtitles. In sidecar mode that
# is an external .ass with nothing positioned in it, which forces a burn-in transcode on
# clients that would direct-play the .srt for free.


def _dialogue_only_track():
    """A track that parses cleanly and holds no sign: every event is plain Default dialogue."""
    t = pysubs2.SSAFile()
    t.styles["Default"] = pysubs2.SSAStyle()
    t.events = [
        pysubs2.SSAEvent(start=0, end=2000, style="Default", text="Just a spoken line."),
        pysubs2.SSAEvent(start=2000, end=4000, style="Default", text="Another spoken line."),
    ]
    return t


def test_a_loaded_track_with_no_kept_signs_builds_no_ass(tmp_path, monkeypatch):
    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nDub line\n\n", encoding="utf-8")
    track = _dialogue_only_track()
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: (track.save(out), True)[1])

    out_ass = str(tmp_path / "out.ass")
    status, signs, dub = dsm.build("fake-video.mkv", str(dub_srt), out_ass)

    assert (status, signs) == ("no-signs", 0), (status, signs, dub)
    assert not os.path.exists(out_ass), "no kept sign event -> no .ass at all"


def test_process_one_keeps_the_srt_when_the_track_had_no_kept_signs(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    srt = tmp_path / ("ep" + dsm.SUFFIX)
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nDub one\n\n", encoding="utf-8")
    track = _dialogue_only_track()
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: (track.save(out), True)[1])
    monkeypatch.setattr(dsm, "find_video", lambda stem: str(tmp_path / "ep.mkv"))
    monkeypatch.setattr(dsm.os, "chown", lambda *a, **k: None)

    assert dsm.process_one(str(srt)) == "no-signs"

    stem = str(srt)[: -len(dsm.SUFFIX)]
    assert srt.exists(), "the dialogue-only .srt must survive (mux's fallback depends on it)"
    assert not os.path.exists(stem + ".eng.dubtitles.ass.work")
    assert not os.path.exists(stem + ".eng.dubtitles.ass.work.part")
    rec = common.read_stages(stem)["signs"]
    assert (rec["outcome"], rec["detail"]) == ("ok", "no-signs"), rec


# --- song detection: OP/ED by token, and dialogue over a song survives ------------------------
#
# Measured 2026-11-18 on the first episode of 27 shows: the old pattern (an "Opening-"/"ED<N>-"
# prefix) recognised song styles in ONE release, Parasyte. "OP", "ED", "OP-E", "ED_ENG",
# "OP - English", "op trans", "EDTL", "Death Note OP" ... got no song span, so whisper's sung
# hallucinations shipped over the fansub's lyrics. With OP/ED matched as a token, 137 more dub
# cards fall inside a song -- and some are real dialogue: Angel Beats! and Frieren S01E28 both
# play the ending over closing lines. On 30 regenerated episodes, 493 cards fell inside a song;
# the release's own fansub had dialogue under 5 of them (four real farewell lines over Frieren's
# ending), lyrics only under the other 488. That is the gate.


@pytest.mark.parametrize(
    "style",
    [
        "OP",
        "ED",
        "op",
        "OP1",
        "OP-E",
        "OP-R-S",
        "ED-R",
        "ED1-Rom",
        "OP_ENG1",
        "OP_ROM3",
        "ED_ENG",
        "EDTL",
        "Op TL",
        "op trans",
        "OP - English",
        "ED - Romaji",
        "ED Kanji",
        "OP Karaoke Fuu v2",
        "Death Note OP",
        "Opening-Romaji-L1",
        "ED1-Japanese",
        "ED Title Cards",
    ],
)
def test_song_family_styles_seen_in_the_library_are_recognised(style):
    assert dsm.SONG_FAMILY_STYLE.search(style), style


@pytest.mark.parametrize(
    "style",
    [
        "Default",
        "Default - Overlap",
        "Editor",
        "Edo",
        "Pop",
        "Open",
        "OPEN",
        "Episode Title",
        "Signs",
        "Insert English",
        "English Lyrics",
        "Crybaby Songs",
        "Ending Card",
    ],
)
def test_words_that_merely_contain_op_or_ed_are_not_songs(style):
    # Insert songs are kept as signs (KEEP_STYLE) but deliberately do not open a song span: they
    # play inside scenes, under dialogue. An "Ending Card" is the end-card illustration, which a
    # next-episode preview is often spoken over.
    assert not dsm.SONG_FAMILY_STYLE.search(style), style


def test_op_and_ed_are_told_apart_for_dedup():
    assert dsm._song_family("OP_ENG1") == "op" and dsm._song_family("Death Note OP") == "op"
    assert dsm._song_family("EDTL") == "ed" and dsm._song_family("ED - Romaji") == "ed"
    assert dsm._song_family("Opening-Kanji-L1") == "op" and dsm._song_family("Signs") is None


def test_a_lyric_line_is_not_reference_dialogue():
    # is_dialogue_event picks repair references and the gate below; an OP/ED lyric is neither.
    assert not common.is_dialogue_event(ev(text="Light it up, baby.", style="OP - English"))
    assert not common.is_dialogue_event(ev(text="Your dreams are where your heart is", style="ED_Eng"))
    assert common.is_dialogue_event(ev(text="A tearful goodbye wouldn't suit us.", style="Default"))


def _plain_song_track():
    t = pysubs2.SSAFile()
    t.styles["OP"] = pysubs2.SSAStyle()
    t.events = [pysubs2.SSAEvent(start=0, end=10000, style="OP", text="the translated lyric")]
    return t


def _two_cards_inside_the_song(tmp_path):
    p = tmp_path / "dub.srt"
    p.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nmisheard lyric\n\n2\n00:00:06,000 --> 00:00:08,000\nA line spoken over the song.\n\n",
        encoding="utf-8",
    )
    return str(p)


def _song_build(tmp_path, monkeypatch, reference):
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: _plain_song_track().save(out) or True)
    monkeypatch.setattr(dsm, "dialogue_intervals", lambda video, *_a: reference)
    out = str(tmp_path / "out.ass")
    status, _signs, _dub = dsm.build("fake.mkv", _two_cards_inside_the_song(tmp_path), out)
    assert status == "ok"
    return {e.plaintext.strip() for e in pysubs2.load(out).events if e.style == "Dubtitles"}


def test_a_plain_op_style_now_opens_a_song_span(tmp_path, monkeypatch):
    assert _song_build(tmp_path, monkeypatch, reference=[(30.0, 31.0, "dialogue elsewhere")]) == set()


def test_dialogue_the_reference_shows_over_a_song_is_kept(tmp_path, monkeypatch):
    texts = _song_build(tmp_path, monkeypatch, reference=[(5.9, 8.2, "Someone is talking here.")])
    assert texts == {"A line spoken over the song."}


def test_a_brush_with_reference_dialogue_does_not_rescue_a_lyric(tmp_path, monkeypatch):
    # 0.2 s of overlap at the card's edge is timing slop, not someone talking under it
    texts = _song_build(tmp_path, monkeypatch, reference=[(2.8, 4.0, "a line that starts as the card ends")])
    assert "misheard lyric" not in texts


def test_without_any_reference_dialogue_the_song_span_drops_everything(tmp_path, monkeypatch):
    # A release with no English dialogue track cannot tell a lyric from a line: today's behaviour.
    assert _song_build(tmp_path, monkeypatch, reference=[]) == set()


@pytest.mark.parametrize(
    "style,text",
    [
        ("OP", r"{\alpha&HDE&\blur0.6}An empty laundromat signals my lucky day"),  # Chainsaw Man S01E01
        ("op trans", "Even the number of several billion heartbeats"),  # Steins;Gate S01E01
    ],
)
def test_opening_lyrics_on_plain_op_styles_are_kept_by_the_classifier_itself(style, text):
    # Dropped by the per-event classifier until OP/ED became a token match; only the
    # named-signs-track rule rescued them. A mixed track now keeps them too.
    assert dsm.keep_event(ev(text=text, style=style), mixed_track=True)


def test_the_start_of_a_sentence_stretched_into_the_song_stays_with_it(tmp_path, monkeypatch):
    # Frieren S01E28: "Denken, the Imperial Mage, I know all about you." is spoken just after the
    # opening, but whisper stretched "Denken," and "the Imperial" back into it. Only "Mage," overlaps
    # the reference line; dropping the two cards before it left "Mage, I know all about you."
    p = tmp_path / "dub.srt"
    p.write_text(
        "1\n00:00:01,000 --> 00:00:02,000\nmisheard lyric.\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\nDenken,\n\n"
        "3\n00:00:05,050 --> 00:00:07,000\nthe Imperial\n\n"
        "4\n00:00:07,050 --> 00:00:09,500\nMage, I know all about you.\n\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: _plain_song_track().save(out) or True)
    monkeypatch.setattr(dsm, "dialogue_intervals", lambda video, *_a: [(8.0, 11.0, "I know you well, Imperial Mage Denken.")])
    out = str(tmp_path / "out.ass")
    dsm.build("fake.mkv", str(p), out)
    texts = [e.plaintext.strip() for e in pysubs2.load(out).events if e.style == "Dubtitles"]
    # The three spared cards are the sentence's start; the source-line merge joins them
    # into the one balanced card the sentence always was.
    assert texts == ["Denken, the Imperial Mage, I know all about you."]


def test_unpunctuated_lyric_lines_are_not_pulled_back_in_by_a_kept_card(tmp_path, monkeypatch):
    # Angel Beats! S01E01's legacy subtitle has no punctuation and back-to-back lyric lines; the card
    # that ends the opening ("I glad they gone Where am I") overlaps the first real line, and an
    # unbounded chain pulled eight full lyric lines back in. Only a short stretched start (<= 3
    # words, <= 2 cards) belongs to the kept sentence.
    p = tmp_path / "dub.srt"
    p.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nthe wind that blows through such a daily life\n\n"
        "2\n00:00:03,050 --> 00:00:05,000\nthe millions of stars are fading away\n\n"
        "3\n00:00:05,050 --> 00:00:09,500\nI glad they gone Where am I\n\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: _plain_song_track().save(out) or True)
    monkeypatch.setattr(dsm, "dialogue_intervals", lambda video, *_a: [(8.0, 11.0, "Where am I?")])
    out = str(tmp_path / "out.ass")
    dsm.build("fake.mkv", str(p), out)
    texts = [e.plaintext.strip() for e in pysubs2.load(out).events if e.style == "Dubtitles"]
    assert texts == ["I glad they gone Where am I"]


# --- source-line merging (issue #183) ----------------------------------------------


def _ev(start_s, end_s, text):
    import pysubs2

    ev = pysubs2.SSAEvent(start=int(start_s * 1000), end=int(end_s * 1000), text=text)
    return ev


def test_a_source_sentence_broken_across_lines_merges_into_one_card():
    """FMAB's source track breaks 'Some kind of object that amplifies...' after 'Some'.
    Shipped line-by-line that is a one-word card; merged it is one balanced card."""
    from dubtitlerr.pipeline.dub_signs_merge import _merge_short_source_lines

    cards = _merge_short_source_lines(
        [
            _ev(1.0, 1.8, "Some"),
            _ev(1.9, 4.0, "kind of object that amplifies alchemical reactions tenfold."),
        ]
    )
    assert len(cards) == 1
    assert cards[0].text == "Some kind of object that amplifies alchemical reactions tenfold."
    assert cards[0].start == 1000 and cards[0].end == 4000


def test_a_sentence_end_is_never_merged_through():
    from dubtitlerr.pipeline.dub_signs_merge import _merge_short_source_lines

    cards = _merge_short_source_lines([_ev(1.0, 2.0, "Done."), _ev(2.1, 3.0, "Next line.")])
    assert len(cards) == 2


def test_a_long_gap_or_an_over_long_join_is_not_merged():
    from dubtitlerr.pipeline.dub_signs_merge import _merge_short_source_lines

    cards = _merge_short_source_lines([_ev(1.0, 2.0, "Wait,"), _ev(3.5, 4.0, "a separate utterance")])
    assert len(cards) == 2
    cards = _merge_short_source_lines([_ev(1.0, 2.0, "x" * 60), _ev(2.1, 3.0, "y" * 40)])
    assert len(cards) == 2  # 100 chars joined > two 42-char lines


def test_turn_markers_block_merging():
    from dubtitlerr.pipeline.dub_signs_merge import _merge_short_source_lines

    cards = _merge_short_source_lines([_ev(1.0, 2.0, "Yes,"), _ev(2.1, 3.0, "- No.")])
    assert len(cards) == 2


def test_a_source_sentence_merges_across_a_0_6s_inter_line_gap():
    """Source tracks routinely leave 0.6-1.0 s between lines of one sentence: 'I' / 'did.'
    at 0.6 s, 'Thank' / 'you for' at 0.2 s. The old 0.5 s ceiling shipped both as
    fragments; 1.0 s merges the sentence and still rejects a real pause."""
    from dubtitlerr.pipeline.dub_signs_merge import _merge_short_source_lines

    cards = _merge_short_source_lines([_ev(1.0, 1.9, "I"), _ev(2.5, 2.9, "did.")])
    assert [c.text for c in cards] == ["I did."]

    cards = _merge_short_source_lines([_ev(1.0, 1.9, "I"), _ev(3.2, 3.6, "did.")])
    assert len(cards) == 2  # 1.3 s is a separate utterance


# --- #422: a sign in the release's own font is dropped (the sidecar carries no fonts) -------


def test_safe_style_font_keeps_safe_unknown_and_empty_fonts():
    styles = {
        "ArialSign": pysubs2.SSAStyle(fontname="Arial"),
        "VerdanaSign": pysubs2.SSAStyle(fontname="Verdana"),
        "NoFont": pysubs2.SSAStyle(fontname=""),
    }
    assert dsm.safe_style_font("ArialSign", styles)
    assert dsm.safe_style_font("VerdanaSign", styles)
    assert dsm.safe_style_font("NoFont", styles)
    assert dsm.safe_style_font("Undefined", styles)  # no style definition -> the player's default face


def test_safe_style_font_rejects_the_release_face():
    styles = {"OP_ROM": pysubs2.SSAStyle(fontname="Gupter Medium"), "ED_ENG": pysubs2.SSAStyle(fontname="Keage No Moon")}
    assert not dsm.safe_style_font("OP_ROM", styles)
    assert not dsm.safe_style_font("ED_ENG", styles)


def test_build_drops_karaoke_in_the_release_font_and_keeps_the_safe_sign(tmp_path, monkeypatch):
    track = pysubs2.SSAFile()
    track.styles["OP_ROM"] = pysubs2.SSAStyle(fontname="Gupter Medium")
    track.styles["Sign"] = pysubs2.SSAStyle(fontname="Arial")
    track.events = [
        pysubs2.SSAEvent(start=1000, end=3000, style="OP_ROM", text=r"{\pos(400,80)}U"),
        pysubs2.SSAEvent(start=1000, end=3000, style="OP_ROM", text=r"{\pos(420,80)}n"),
        pysubs2.SSAEvent(start=5000, end=7000, style="Sign", text=r"{\pos(100,200)}Ohashi Inn"),
    ]

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: track.save(out) or True)
    monkeypatch.setattr(dsm, "list_attachment_filenames", lambda video: [])
    monkeypatch.setattr(dsm, "signs_track_dedicated", lambda video, langs: True)
    monkeypatch.setattr(dsm, "signs_track_is_text", lambda video, langs: False)

    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub line\n\n", encoding="utf-8")
    out_ass = str(tmp_path / "out.ass")

    status, signs, dub = dsm.build("fake.mkv", str(dub_srt), out_ass)
    assert status == "ok"
    assert signs == 1
    res = pysubs2.load(out_ass)
    sign_texts = [e.plaintext.strip() for e in res.events if e.style != "Dubtitles"]
    assert sign_texts == ["Ohashi Inn"]


# --- #422: an attached font is embedded in the [Fonts] section instead of dropping the sign ---


def _libass_decode(text):
    """decode_chars() from libass's ass.c: four chars per three bytes, (c - 33) & 63."""
    out = bytearray()
    size = len(text)
    full = size // 4 * 4
    for i in range(0, full, 4):
        value = 0
        for c in text[i : i + 4]:
            value = (value << 6) | ((ord(c) - 33) & 63)
        out += (value >> 16).to_bytes(1, "big") + ((value >> 8) & 0xFF).to_bytes(1, "big") + (value & 0xFF).to_bytes(1, "big")
    rest = size - full
    if rest == 2:
        value = ((ord(text[full]) - 33) & 63) << 18 | ((ord(text[full + 1]) - 33) & 63) << 12
        out.append(value >> 16 & 0xFF)
    elif rest == 3:
        value = (
            ((ord(text[full]) - 33) & 63) << 18 | ((ord(text[full + 1]) - 33) & 63) << 12 | ((ord(text[full + 2]) - 33) & 63) << 6
        )
        out += ((value >> 16) & 0xFF).to_bytes(1, "big") + ((value >> 8) & 0xFF).to_bytes(1, "big")
    return bytes(out)


def test_uuencode_font_roundtrips_through_the_libass_decoder():
    data = bytes(range(256)) * 3 + b"\x00\x01"
    lines = dsm.uuencode_font(data)
    assert all(len(line) <= 80 for line in lines)
    assert _libass_decode("".join(lines)) == data


def test_embed_style_font_reads_the_attachment(monkeypatch):
    calls = []
    monkeypatch.setattr(dsm, "extract_attachment", lambda video, ordinal: calls.append(ordinal) or b"fontbytes")
    cache = {}
    styles = {"OP": pysubs2.SSAStyle(fontname="Gupter Medium")}
    attachments = ["Arial.ttf", "GupterMedium-Medium.ttf"]
    assert dsm.embed_style_font("OP", styles, "v.mkv", attachments, cache)
    assert calls == [1]
    name, lines = cache["gupter medium"]
    assert name == "GupterMedium-Medium.ttf"
    assert _libass_decode("".join(lines)) == b"fontbytes"


def test_embed_style_font_false_without_the_attachment(monkeypatch):
    monkeypatch.setattr(dsm, "extract_attachment", lambda video, ordinal: None)
    cache = {}
    styles = {"OP": pysubs2.SSAStyle(fontname="Gupter Medium")}
    assert not dsm.embed_style_font("OP", styles, "v.mkv", ["Arial.ttf"], cache)
    assert cache["gupter medium"] is None


def test_build_embeds_the_attached_font_and_keeps_the_karaoke(tmp_path, monkeypatch):
    track = pysubs2.SSAFile()
    track.styles["OP_ROM"] = pysubs2.SSAStyle(fontname="Gupter Medium")
    track.events = [
        pysubs2.SSAEvent(start=1000, end=3000, style="OP_ROM", text=r"{\pos(400,80)}U"),
        pysubs2.SSAEvent(start=1000, end=3000, style="OP_ROM", text=r"{\pos(420,80)}n"),
    ]

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [0])
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: track.save(out) or True)
    monkeypatch.setattr(dsm, "signs_track_dedicated", lambda video, langs: True)
    monkeypatch.setattr(dsm, "signs_track_is_text", lambda video, langs: False)
    monkeypatch.setattr(dsm, "attachment_filenames", lambda video: ["Arial.ttf", "GupterMedium-Medium.ttf"])
    monkeypatch.setattr(dsm, "extract_attachment", lambda video, ordinal: b"fontbytes" if ordinal == 1 else None)

    dub_srt = tmp_path / "dub.srt"
    dub_srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nDub line\n\n", encoding="utf-8")
    out_ass = str(tmp_path / "out.ass")

    status, signs, dub = dsm.build("fake.mkv", str(dub_srt), out_ass)
    assert status == "ok"
    assert signs == 2
    res = pysubs2.load(out_ass)
    assert [e.plaintext.strip() for e in res.events if e.style != "Dubtitles"] == ["U", "n"]
    assert "GupterMedium-Medium.ttf" in res.fonts_opaque
    assert "GupterMedium-Medium.ttf" in open(out_ass, encoding="utf-8").read()


# --- #425: SIGNS_MERGE off (the default) ships the dialogue-only .srt -------------------


def test_signs_merge_is_off_by_default(monkeypatch):
    monkeypatch.delenv("SIGNS_MERGE", raising=False)
    assert dsm.signs_merge_enabled() is False
    monkeypatch.setenv("SIGNS_MERGE", "1")
    assert dsm.signs_merge_enabled() is True


def test_with_signs_off_the_srt_is_the_product_and_no_build_runs(tmp_path, monkeypatch):
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, lambda p: pytest.fail("build must not run"))
    monkeypatch.setenv("SIGNS_MERGE", "0")
    assert dsm.process_one(srt) == "disabled"
    rec = common.read_stages(stem)["signs"]
    assert (rec["outcome"], rec["detail"]) == ("ok", "disabled")
    assert os.path.exists(srt) and not os.path.exists(ass)


def test_with_signs_off_an_earlier_signs_ass_is_removed(tmp_path, monkeypatch):
    """mux prefers an .ass: one left from a signs-on run would ship the older text."""
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, lambda p: pytest.fail("build must not run"))
    with open(ass, "w") as f:
        f.write("[Script Info]\n")
    monkeypatch.setenv("SIGNS_MERGE", "off")
    assert dsm.process_one(srt) == "disabled"
    assert os.path.exists(srt) and not os.path.exists(ass)


# --- #479: whisper's lines inside songs go even with signs off --------------------------


def _song_case(tmp_path, monkeypatch, spoken, style="OP English"):
    """A 4-card .srt whose cards 2 and 3 sit inside a song at 10-20 s."""
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch, lambda p: pytest.fail("build must not run"))
    monkeypatch.setenv("SIGNS_MERGE", "0")
    with open(srt, "w", encoding="utf-8") as f:
        f.write(
            "1\n00:00:01,000 --> 00:00:03,000\nBefore it.\n\n"
            "2\n00:00:11,000 --> 00:00:13,000\nInvented lyric.\n\n"
            "3\n00:00:15,000 --> 00:00:17,000\n- Two\n- speakers.\n\n"
            "4\n00:00:30,000 --> 00:00:32,000\n<i>After it.</i>\n\n"
        )

    def extract(video, idx, out):
        subs = pysubs2.SSAFile()
        subs.styles[style] = pysubs2.SSAStyle()
        subs.events = [pysubs2.SSAEvent(start=10000, end=20000, text="la la", style=style)]
        subs.save(out)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [2])
    monkeypatch.setattr(dsm, "signs_track_dedicated", lambda video, langs: True)
    monkeypatch.setattr(dsm, "extract", extract)
    monkeypatch.setattr(dsm, "_reference_dialogue_ms", lambda video, cards: spoken)
    return srt, ass


def test_with_signs_off_song_cards_are_dropped_and_the_rest_is_untouched(tmp_path, monkeypatch):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000), (15000, 17000)], style="OP Romaji")
    assert dsm.process_one(srt) == "disabled"
    assert open(srt, encoding="utf-8").read() == (
        "1\n00:00:01,000 --> 00:00:03,000\nBefore it.\n\n"
        "2\n00:00:15,000 --> 00:00:17,000\n- Two\n- speakers.\n\n"
        "3\n00:00:30,000 --> 00:00:32,000\n<i>After it.</i>\n\n"
    )
    assert not os.path.exists(ass)
    once = open(srt, "rb").read()
    assert dsm.process_one(srt) == "disabled" and open(srt, "rb").read() == once


def test_with_signs_off_english_lyrics_show_at_the_top(tmp_path, monkeypatch):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000), (15000, 17000)])
    assert dsm.process_one(srt) == "disabled"
    assert os.path.exists(ass) and not os.path.exists(srt), "mux ships the .ass"
    subs = pysubs2.load(ass)
    lyric = [e for e in subs.events if e.style == "Lyrics"]
    assert [(e.start, e.end, e.plaintext) for e in lyric] == [(10000, 20000, "la la")]
    assert subs.styles["Lyrics"].alignment == pysubs2.Alignment.TOP_CENTER
    assert [e.plaintext for e in subs.events if e.style == "Dubtitles"] == ["Before it.", "- Two\n- speakers.", "After it."]
    from dubtitlerr.pipeline import episode_quality, publish_gate

    assert len(publish_gate.parse_ass(open(ass, encoding="utf-8").read(), strict=True)) == 3, "lyrics are not dialogue"
    assert episode_quality.ass_role("Lyrics", True) == "song"


def _lyric(start, end, text, style="OP - English"):
    return pysubs2.SSAEvent(start=start, end=end, text=text, style=style)


def test_plain_lyrics_shows_each_line_once():
    layers = [_lyric(0, 3000, "{\\bord3}One line here"), _lyric(0, 3000, "{\\clip(0,0,9,9)}One line here")]
    again = [_lyric(60000, 63000, "One line here")]  # the chorus comes round again
    frames = [_lyric(5000 + 40 * i, 5040 + 40 * i, "Frame by frame") for i in range(50)]
    assert dsm.plain_lyrics(layers + again + frames) == [
        (0, 3000, "One line here"),
        (5000, 7000, "Frame by frame"),
        (60000, 63000, "One line here"),
    ]


def test_plain_lyrics_keeps_only_english_text():
    assert dsm.plain_lyrics([_lyric(0, 3000, "Sora wo miageru", "OP - Romaji"), _lyric(0, 3000, "\u7a7a", "OP - English")]) == []
    assert dsm.plain_lyrics([_lyric(0, 3000, "{\\p1}m 0 0 l 9 9{\\p0}")]) == []


def _sign(start, end, text, style="Signs", y=None):
    place = f"{{\\pos(400,{y})}}" if y is not None else ""
    return pysubs2.SSAEvent(start=start, end=end, text=place + text, style=style)


def test_plain_signs_joins_the_pieces_of_one_card_top_to_bottom():
    card = [
        _sign(1000, 6000, "The first wall is far away,\\Nand the second is close.", y=300),
        _sign(1000, 6000, "Public Information", y=100),
        _sign(1100, 6000, "bbbbbbbbbbbb", y=200),
        _sign(1000, 6000, "About the Walls", y=200),
        _sign(1000, 6000, "Public Information", y=101),  # a second layer
    ]
    assert dsm.plain_signs(card, []) == [
        (1000, 6000, "Public Information\\NAbout the Walls\\NThe first wall is far away, and the second is close.")
    ]


def test_plain_signs_never_stacks_more_than_two_blocks():
    signs = [_sign(1000 * i, 20000, f"Sign number {i}") for i in range(5)]
    assert [a for a, _b, _t in dsm.plain_signs(signs, [])] == [0, 1000]


def test_a_signs_track_that_is_really_dialogue_gives_nothing():
    lines = [_sign(4000 * i, 4000 * i + 2000, f"Spoken line {i}") for i in range(10)]
    cards = [pysubs2.SSAEvent(start=4000 * i, end=4000 * i + 2000, text="x") for i in range(10)]
    assert dsm.plain_signs(lines, cards) == []
    assert len(dsm.plain_signs(lines[:2], cards)) == 2


def test_with_signs_off_one_releases_signs_show_and_the_srt_goes(tmp_path, monkeypatch):
    """Two releases' versions of the same signs in one video: the fuller one shows, alone."""
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[])

    def extract(video, idx, out):
        subs = pysubs2.SSAFile()
        subs.events = [_sign(5000, 8000, {2: "Tokyo", 3: "Tokyo Station"}[idx], "Default")]
        subs.save(out)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [2, 3])
    monkeypatch.setattr(dsm, "extract", extract)
    assert dsm.process_one(srt) == "disabled" and not os.path.exists(srt)
    subs = pysubs2.load(ass)
    assert [e.plaintext for e in subs.events if e.style == "Signs"] == ["Tokyo Station"]
    assert sum(e.style == "Dubtitles" for e in subs.events) == 4, "no reference dialogue: every card stays"


def test_with_signs_off_one_bad_track_does_not_hide_the_others(tmp_path, monkeypatch):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[])

    def extract(video, idx, out):
        if idx == 2:
            raise OSError("bad track")
        subs = pysubs2.SSAFile()
        subs.events = [_sign(5000, 8000, "Tokyo Station", "Default")]
        subs.save(out)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [2, 3])
    monkeypatch.setattr(dsm, "extract", extract)
    assert dsm.process_one(srt) == "disabled"
    assert [e.plaintext for e in pysubs2.load(ass).events if e.style == "Signs"] == ["Tokyo Station"]


def test_plain_lyrics_drops_words_animated_one_by_one():
    words = [_lyric(300 * i, 300 * i + 900, w, "ED_ENG") for i, w in enumerate(["Look", "at", "that", "sky"])]
    assert dsm.plain_lyrics(words) == []
    assert dsm.plain_lyrics([*words, _lyric(0, 3000, "Look at that sky", "ED_ENG")]) == [(0, 3000, "Look at that sky")]


def test_with_signs_off_no_reference_dialogue_leaves_song_cards_alone(tmp_path, monkeypatch):
    srt, _ass = _song_case(tmp_path, monkeypatch, spoken=[])
    before = open(srt, "rb").read()
    assert dsm.process_one(srt) == "disabled" and open(srt, "rb").read() == before


def test_with_signs_off_an_unmarked_song_changes_nothing(tmp_path, monkeypatch):
    srt, _ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)], style="Default")
    before = open(srt, "rb").read()
    assert dsm.process_one(srt) == "disabled" and open(srt, "rb").read() == before


def test_with_signs_off_an_unreadable_track_does_not_hold_the_episode(tmp_path, monkeypatch):
    srt, _ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)])
    before = open(srt, "rb").read()

    def boom(video, idx, out):
        raise OSError("ffmpeg")

    monkeypatch.setattr(dsm, "extract", boom)
    assert dsm.process_one(srt) == "disabled" and open(srt, "rb").read() == before


# --- more signs and songs from the release's own tracks (#454) ---


def test_plain_lyrics_takes_an_unlabelled_song_only_when_it_reads_as_english():
    english = ["The night is falling on the town", "And I will wait for you", "Nothing can hold me now"]
    romaji = ["Yoru ga kuru made", "Kimi to aruku michi", "Sora wa takaku hikaru"]
    rows = lambda lines, style: [_lyric(5000 * i, 5000 * i + 3000, t, style) for i, t in enumerate(lines)]  # noqa: E731
    assert [t for _a, _b, t in dsm.plain_lyrics(rows(english, "Death Note OP"))] == english
    assert dsm.plain_lyrics(rows(romaji, "Death Note OP")) == []
    assert dsm.plain_lyrics(rows(english, "OP Romaji")) == [], "a label beats the guess"
    assert dsm.plain_lyrics(rows(english[:2], "ED")) == [], "too little to tell a language from"


def test_a_font_name_is_not_a_romaji_song():
    assert dsm._song_lang_hint("sign_TimesNewRoman") is None
    assert dsm._song_lang_hint("OP Roma") == "romaji"


@pytest.mark.parametrize(
    ("text", "style", "sign"),
    [
        ("NORTH GATE", "Default", True),  # capitals the dub does not say
        ("GO HOME NOW", "Default", False),  # the dub says it
        ("LOOK OUT!", "Default", False),  # a shout
        ("{\\an8}A quiet caption", "Default", False),  # lifted, but the dub is speaking
        ("{\\move(1,1,2,2)}Something else", "Default", False),  # an effect on a spoken line
        ("{\\pos(5,5)}Placed text", "Default", True),
        ("{\\pos(5,5)}Go home now", "Default", False),
        ("{\\pos(5,5)}Go home now", "Signs", True),  # a sign the dub reads aloud is still a sign
        ("Plain words", "Default", False),
    ],
)
def test_dialogue_track_signs(text, style, sign):
    spoken = [(1000, 3000, {"go", "home", "now"})]
    assert dsm._dialogue_track_sign(pysubs2.SSAEvent(start=1000, end=3000, text=text, style=style), spoken) is sign


def test_a_lifted_line_counts_when_the_dub_is_silent():
    ev = pysubs2.SSAEvent(start=9000, end=11000, text="{\\an8}A quiet caption", style="Default")
    assert dsm._dialogue_track_sign(ev, [(1000, 3000, {"go"})])


def test_extra_signs_never_repeat_or_crowd_a_shown_one():
    shown = [(10000, 12000, "Station")]
    extra = [(11000, 13000, "Other"), (13000, 14000, "Station"), (40000, 42000, "Station"), (20000, 21000, "New")]
    assert dsm._add_signs(shown, extra) == [shown[0], (20000, 21000, "New"), (40000, 42000, "Station")]


def test_signs_come_from_the_dialogue_track_too(tmp_path, monkeypatch):
    from dubtitlerr.core import reftracks

    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)])
    asked = {}

    def references(video, sample_text=None, **kwargs):
        asked["sample"] = sample_text
        return [SimpleNamespace(index=7)]

    monkeypatch.setattr(reftracks, "references", references)
    sign = pysubs2.SSAEvent(start=40000, end=42000, text="NORTH GATE", style="Default")
    monkeypatch.setattr(dsm, "_load_stream_events", lambda video, idx: [sign] if idx == 7 else [])
    assert dsm.process_one(srt) == "disabled"
    assert [e.plaintext for e in pysubs2.load(ass).events if e.style == "Signs"] == ["NORTH GATE"]
    assert "Before it." in asked["sample"], "untitled dub captions are found by comparing words (#479)"


def test_a_picture_signs_track_gives_only_what_the_dub_does_not_say(tmp_path, monkeypatch):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)])

    def extract(video, idx, out):
        subs = pysubs2.SSAFile()
        subs.events = [
            pysubs2.SSAEvent(start=1000, end=3000, text="Before it."),
            pysubs2.SSAEvent(start=40000, end=42000, text="North Gate"),
        ]
        subs.save(out)
        return True

    monkeypatch.setattr(dsm, "extract", extract)
    monkeypatch.setattr(dsm.picture_subs, "is_picture", lambda video, idx: True)
    assert dsm.process_one(srt) == "disabled"
    assert [e.plaintext for e in pysubs2.load(ass).events if e.style == "Signs"] == ["North Gate"]


def test_song_lines_are_judged_without_untitled_dub_captions(monkeypatch):
    from dubtitlerr.core import reftracks

    asked = []
    monkeypatch.setattr(reftracks, "references", lambda video, sample_text=None, **k: asked.append(sample_text) or [])
    dsm._reference_dialogue_ms("v.mkv", [pysubs2.SSAEvent(text="{\\i1}We went"), pysubs2.SSAEvent(text="home.")])
    assert asked == ["We went home."], "the dub's words are what tells its captions from a translation (#479)"


# --- a track called "Signs" that holds the dub's captions (#611) --------------------------

_WORDS = [
    f"{a}{b}"
    for a in ("ba", "ke", "li", "mo", "ru", "ta", "vi", "zo")
    for b in ("dan", "fel", "gor", "hin", "jup", "lom", "nar", "pes")
]


def _lines(n, step):
    return [" ".join(_WORDS[(i * step + k * 5) % len(_WORDS)] for k in range(6)) for i in range(n)]


def _named_signs_build(tmp_path, monkeypatch, named_lines, dub_lines):
    """Stream 5 calls itself signs; stream 3 is the release's dialogue track with one placed sign."""
    srt = tmp_path / "ep.eng.dubtitles.srt.work"
    dub = pysubs2.SSAFile()
    dub.events = [pysubs2.SSAEvent(start=i * 3000, end=i * 3000 + 2000, text=t) for i, t in enumerate(dub_lines)]
    dub.save(str(srt), format_="srt")
    named, dialogue = pysubs2.SSAFile(), pysubs2.SSAFile()
    named.events = [pysubs2.SSAEvent(start=i * 3000, end=i * 3000 + 2000, text=t) for i, t in enumerate(named_lines)]
    dialogue.append(pysubs2.SSAEvent(start=1000, end=2000, text="Plain fansub dialogue."))
    dialogue.append(pysubs2.SSAEvent(start=5000, end=6000, text=r"{\pos(100,100)}a sign"))
    monkeypatch.setattr(
        common, "_probe_sub_tracks", lambda video, langs, codecs=None: [(3, "English", "eng"), (5, "English Signs/Songs", "eng")]
    )
    monkeypatch.setattr(dsm, "extract", lambda video, idx, out: (named if idx == 5 else dialogue).save(out) or True)
    out = str(tmp_path / "out.ass")
    status, signs, _dub = dsm.build("fake.mkv", str(srt), out)
    assert status == "ok"
    return signs, [e.plaintext for e in pysubs2.load(out, format_="ass").events if e.style != "Dubtitles"]


def test_a_signs_track_that_says_what_the_dub_says_is_not_shown(tmp_path, monkeypatch):
    dub = _lines(60, 7)
    assert _named_signs_build(tmp_path, monkeypatch, dub, dub) == (1, ["a sign"])


def test_a_long_signs_track_with_its_own_text_is_kept_whole(tmp_path, monkeypatch):
    signs, _texts = _named_signs_build(tmp_path, monkeypatch, [f"notice {i} on wall {i * 7}" for i in range(60)], _lines(60, 7))
    assert signs == 60


def test_a_short_signs_track_is_never_judged_by_its_words(tmp_path, monkeypatch):
    dub = _lines(60, 7)
    signs, _texts = _named_signs_build(tmp_path, monkeypatch, dub[:20], dub)
    assert signs == 20
