from dubtitlerr.core import common, media_select
from dubtitlerr.pipeline import mux


def _video(tmp_path):
    stem = tmp_path / "Show" / "ep01"
    stem.parent.mkdir(parents=True)
    (stem.parent / "ep01.mkv").write_text("")
    return str(stem)


def _tracks(*langs):
    return [{"codec_type": "audio", "tags": {"language": lang}} for lang in langs]


def test_all_english_audio_is_english_original(tmp_path, monkeypatch):
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("eng", "en"))
    assert mux.english_original(stem)


def test_a_japanese_track_means_there_is_a_dub(tmp_path, monkeypatch):
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("jpn", "eng"))
    assert not mux.english_original(stem)


def test_a_probe_failure_is_not_english_original(tmp_path, monkeypatch):
    stem = _video(tmp_path)

    def boom(v, timeout):
        raise media_select.MediaProbeError("unreadable")

    monkeypatch.setattr(media_select, "probe_audio_streams", boom)
    assert not mux.english_original(stem)


def test_no_video_is_not_english_original(tmp_path):
    assert not mux.english_original(str(tmp_path / "missing"))


def test_process_refuses_to_publish_an_english_original_episode(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = _video(tmp_path)
    (tmp_path / "Show" / "ep01.eng.dubtitles.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nhi\n\n")
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("eng"))
    assert mux.process(stem + ".mkv", apply=True) == "english-original"
    assert common.read_stages(stem)["mux"]["outcome"] == "english-original"
    assert sorted(p.name for p in (tmp_path / "Show").iterdir()) == ["ep01.eng.dubtitles.srt", "ep01.mkv"]


def test_cli_answers_for_merge_pass(tmp_path, monkeypatch):
    stem = _video(tmp_path)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("eng"))
    assert mux.main(["--english-original", stem]) == 0
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda v, timeout: _tracks("jpn"))
    assert mux.main(["--english-original", stem]) == 1
