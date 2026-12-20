"""mux's English-original gate: classification, case-insensitive video extensions, and the
FAIL-CLOSED probe answer (#307) -- a probe failure skips the episode this pass (no media
processed, nothing published) and records the reason, it never means "dubbed show, process
it". The shared rule itself is ``media_select.classify_original``."""

import pytest

from dubtitlerr.core import artifact_store, common, media_select
from dubtitlerr.pipeline import mux


def _video(tmp_path, name="ep01.mkv"):
    stem = tmp_path / "Show" / "ep01"
    stem.parent.mkdir(parents=True, exist_ok=True)
    (stem.parent / name).write_text("")
    return str(stem)


def _tracks(*langs):
    return [{"codec_type": "audio", "tags": {"language": lang}} for lang in langs]


def _boom(v, timeout):
    raise media_select.MediaProbeError("unreadable")


# --- classification (unchanged by #307) ----------------------------------------------


def test_all_english_audio_is_english_original(tmp_path, monkeypatch):
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("eng", "en"))
    assert mux.original_state(stem) == (media_select.ORIGINAL_ENGLISH, "")


def test_a_japanese_track_means_there_is_a_dub(tmp_path, monkeypatch):
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("jpn", "eng"))
    assert mux.original_state(stem)[0] == media_select.ORIGINAL_DUBBED


def test_an_untagged_track_stays_a_dub_show(tmp_path, monkeypatch):
    """Unknown is not English: the `und` case keeps flowing to the audio-selection gate."""
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("und"))
    assert mux.original_state(stem)[0] == media_select.ORIGINAL_DUBBED


def test_no_video_is_not_a_probe_failure(tmp_path):
    """No video is nothing to probe (the looking stage records "no-video"), not an unknown."""
    assert mux.original_state(str(tmp_path / "missing")) == (media_select.ORIGINAL_DUBBED, "")


# --- case-insensitive video extensions (#307) -----------------------------------------


def test_find_video_matches_the_extension_in_any_case(tmp_path):
    stem = _video(tmp_path, name="ep01.MKV")
    assert common.find_video(stem) == str(tmp_path / "Show" / "ep01.MKV")


@pytest.mark.parametrize("name", ["ep01.MKV", "ep01.Mp4", "ep01.M4V", "ep01.m4v"])
def test_the_gate_probes_an_any_case_extension(tmp_path, monkeypatch, name):
    """ep01.MKV used to be never probed (the lookup was lowercase-only) and the episode was
    simply processed. The gate must probe whatever case the file carries."""
    stem = _video(tmp_path, name=name)
    seen = []

    def probe(v, timeout):
        seen.append(v)
        return _tracks("eng")

    monkeypatch.setattr(media_select, "probe_audio_streams", probe)
    assert mux.original_state(stem) == (media_select.ORIGINAL_ENGLISH, "")
    assert seen == [str(tmp_path / "Show" / name)]


# --- probe failure is fail closed (#307) ----------------------------------------------


def test_a_probe_failure_is_not_a_dub_show(tmp_path, monkeypatch):
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", _boom)
    state, reason = mux.original_state(stem)
    assert state == media_select.ORIGINAL_PROBE_FAILED
    assert "unreadable" in reason


def test_a_probe_with_no_audio_streams_is_unknown_too(tmp_path, monkeypatch):
    """ffprobe can "succeed" with an empty stream list on a corrupt container: no verdict
    about the original language is still no verdict, so it fails closed like an error."""
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: [])
    assert mux.original_state(stem)[0] == media_select.ORIGINAL_PROBE_FAILED


def test_process_fails_closed_on_a_probe_failure_and_records_the_reason(tmp_path, monkeypatch):
    """No media processed, no publication: the sidecar and the video stay untouched and no
    delivery stamp is written -- the episode is simply skipped this pass and retried."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = _video(tmp_path)
    (tmp_path / "Show" / "ep01.eng.dubtitles.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nhi\n\n")
    monkeypatch.setattr(media_select, "probe_audio_streams", _boom)
    assert mux.process(stem + ".mkv", apply=True) == "probe-failed"
    rec = common.read_stages(stem)["mux"]
    assert rec["outcome"] == "probe-failed"
    assert "unreadable" in rec["detail"]
    assert sorted(p.name for p in (tmp_path / "Show").iterdir()) == ["ep01.eng.dubtitles.srt", "ep01.mkv"]
    assert not artifact_store.exists(stem, "done")


def test_probe_failed_is_a_failed_stage_outcome():
    """A held-back episode must read as held back: "probe-failed" is NOT in the passed set."""
    assert "probe-failed" in common.STAGE_OUTCOMES
    assert "probe-failed" not in common._PASSED_OUTCOMES


# --- the ordinary paths are unchanged -------------------------------------------------


def test_an_english_original_now_runs_the_normal_path(tmp_path, monkeypatch):
    """#415: the owner publishes English originals; the gate no longer stops them, and records
    nothing for them (here: the no-sidecar answer, which sits after the gate)."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("eng"))
    assert mux.process(stem + ".mkv", apply=True) == "no-sub"
    assert (common.read_stages(stem).get("mux") or {}).get("outcome") != "english-original"


def test_a_dub_show_still_runs_the_normal_path(tmp_path, monkeypatch):
    """Classification unchanged: a non-English original gets past the gate to the rest of
    mux (here: the no-sidecar answer, which sits after the gate)."""
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("jpn", "eng"))
    assert mux.process(stem + ".mkv", apply=False) == "no-sub"


# --- the pre-repair gate merge_pass.sh drives -----------------------------------------


def test_cli_answers_for_merge_pass(tmp_path, monkeypatch, capsys):
    """Exit 0 = English original, 1 = dub show (both processed since #415), 2 = probe failed
    (fail closed: skip and retry, recorded with its reason). merge_pass.sh checks the printed
    state with the exit code before allowing repair."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("eng"))
    assert mux.main(["--english-original", stem]) == 0
    assert "mux" not in common.read_stages(stem)

    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("jpn"))
    assert mux.main(["--english-original", stem]) == 1
    assert capsys.readouterr().out.splitlines() == ["english-original", "dubbed"]

    monkeypatch.setattr(media_select, "probe_audio_streams", _boom)
    assert mux.main(["--english-original", stem]) == 2
    rec = common.read_stages(stem)["mux"]
    assert rec["outcome"] == "probe-failed"
    assert "unreadable" in rec["detail"]


def test_the_gate_answer_survives_a_store_that_cannot_record(tmp_path, monkeypatch):
    """A recording failure must never flip fail-closed into fail-open: merge_pass.sh reads
    the verdict and exit code together."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", _boom)

    def broken(*a, **kw):
        raise OSError("store unwritable")

    monkeypatch.setattr(mux, "write_stage", broken)
    assert mux.main(["--english-original", stem]) == 2


def test_find_video_does_not_fold_the_episode_name(tmp_path):
    stem = _video(tmp_path, "EP01.MKV")
    assert common.find_video(stem) is None


def test_process_probes_the_actual_video_with_a_shared_stem(tmp_path, monkeypatch):
    stem = _video(tmp_path)
    _video(tmp_path, "ep01.MP4")
    seen = []

    def probe(video, timeout):
        seen.append(video)
        if not video.endswith(".MP4"):
            raise media_select.MediaProbeError("the sibling must not be probed")
        return _tracks("eng")

    monkeypatch.setattr(media_select, "probe_audio_streams", probe)
    assert mux.process(stem + ".MP4", apply=False) != "probe-failed"  # the sibling .mkv would fail
    assert seen == [stem + ".MP4"]
