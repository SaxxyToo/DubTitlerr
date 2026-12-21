"""Independent speech evidence must survive comparison without subtitle text leaking."""

import json

import pytest

from tools import speech_audit as audit


def test_interior_loss_cannot_be_cancelled_by_new_coverage_elsewhere():
    speech = [[0, 2000], [1000, 3000], [4000, 6000]]
    before = [[0, 3000], [5000, 6000]]
    after = [[0, 1000], [2000, 3000], [4000, 6000]]
    result = audit.compare(speech, before, after)
    assert result["speech_ms"] == 5000
    assert result["before_coverage"] == result["coverage"] == 0.8
    assert result["lost_ms"] == result["gained_ms"] == 1000
    assert result["lost"] == [[1000, 2000]]
    assert result["gained"] == [[4000, 5000]]
    assert result["uncovered"] == [[1000, 2000]]


def test_no_detected_speech_is_not_perfect_coverage():
    assert audit.compare([], [], [])["coverage"] is None


def test_overlapping_cards_and_reflow_leave_no_loss():
    result = audit.compare([[0, 3000]], [[500, 2500]], [[1500, 2500], [500, 1800]])
    assert result["uncovered"] == [[0, 500], [2500, 3000]]
    assert not result["lost"] and not result["gained"]


def test_cli_flags_lost_speech_without_printing_words(tmp_path, monkeypatch, capsys):
    old = tmp_path / "a.srt"
    new = tmp_path / "b.srt.work"
    old.write_text("1\n00:00:00,000 --> 00:00:03,000\nPrivate fixture.\n")
    new.write_text("1\n00:00:02,000 --> 00:00:03,000\nPrivate fixture.\n")
    monkeypatch.setattr(audit, "voiced_intervals", lambda _: [[0, 3000]])
    assert audit.main(["audio.wav", str(old), str(new)]) == 1
    out = capsys.readouterr().out
    assert "Private" not in out
    assert json.loads(out)["lost"] == [[0, 2000]]


def test_missing_detector_is_an_error(monkeypatch):
    monkeypatch.setattr(audit.vad, "webrtcvad", None)
    with pytest.raises(RuntimeError, match="webrtcvad"):
        audit.voiced_intervals("missing.wav")


def test_frame_detection_joins_voiced_frames_and_never_pads_partial_audio(tmp_path, monkeypatch):
    import wave
    from types import SimpleNamespace

    path = tmp_path / "dub.wav"
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "PCM"))
        f.writeframes(b"\0" * (4 * 960 + 22))
    decisions = iter([True, True, False, True])

    def detect(frame, rate):
        assert len(frame) == 960 and rate == 16000
        return next(decisions)

    monkeypatch.setattr(audit.vad, "webrtcvad", SimpleNamespace(Vad=lambda _: SimpleNamespace(is_speech=detect)))
    assert audit.voiced_intervals(path) == [[0, 60], [90, 120]]


def test_speech_missed_by_both_files_is_still_visible():
    result = audit.compare([[0, 2000], [3000, 4000]], [[0, 2000]], [[0, 2000]])
    assert result["uncovered"] == [[3000, 4000]]
    assert not result["lost"]


def test_signs_do_not_cover_speech(tmp_path):
    path = tmp_path / "merged.ass.work"
    path.write_text(
        "[V4+ Styles]\nStyle: Dubtitles,Arial\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:03.00,Signs,,0,0,0,,Title\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Dubtitles,,0,0,0,,Dialogue.\n"
    )
    assert audit.dialogue(path)[0] == [[1000, 2000]]


def test_unrelated_baseline_cannot_report_success(tmp_path, monkeypatch, capsys):
    path = tmp_path / "old.srt"
    path.write_text("1\n00:01:00,000 --> 00:01:03,000\nExample.\n")
    monkeypatch.setattr(audit, "voiced_intervals", lambda _: [[0, 3000]])
    assert audit.main(["audio.wav", str(path), str(path)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["before_coverage"] == 0
    assert report["uncovered"] == [[0, 3000]]


@pytest.mark.parametrize("missing", [2, 100])
def test_truncated_wav_including_partial_frame_is_rejected(tmp_path, monkeypatch, missing):
    import wave
    from types import SimpleNamespace

    path = tmp_path / "dub.wav"
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "PCM"))
        f.writeframes(b"\0" * (2 * 960 + 22))
    path.write_bytes(path.read_bytes()[:-missing])
    detector = SimpleNamespace(is_speech=lambda *_: True)
    monkeypatch.setattr(audit.vad, "webrtcvad", SimpleNamespace(Vad=lambda _: detector))
    with pytest.raises(ValueError, match="truncated"):
        audit.voiced_intervals(path)
